"""HTTP routes for capability-bound MCP Apps.

The registry and lifecycle live in :mod:`clio_agent.gact.mcp_apps`; this module
only adapts those domain operations to the GACT wire surface.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from clio_agent.gact import view_pending
from clio_agent.gact.file_view_routes import register_file_view_routes
from clio_agent.gact.mcp_app_calls import set_saved_display_mode
from clio_agent.gact.mcp_app_cleanup import _cleanup_record
from clio_agent.gact.mcp_app_context import (
    app_context_block,
    forget_closed_app,
    provenance,
    stored_app_context,
)
from clio_agent.gact.mcp_app_downloads import DownloadRefused, save_app_download
from clio_agent.gact.mcp_app_link import served_operations
from clio_agent.gact.mcp_app_look_routes import register_app_look_routes
from clio_agent.gact.mcp_app_sandbox import (
    _SANDBOX_DOCUMENT,
    _csp_header,
    _host_origin,
    _sandbox_url,
)
from clio_agent.gact.mcp_app_sandbox_origin import (
    SandboxHostUnavailable,
    sandbox_host_matches,
)
from clio_agent.gact.mcp_app_service import (
    close_app_service,
    record_service_reason,
    service_csp_sources,
    service_descriptor_fields,
)
from clio_agent.gact.mcp_app_service_declaration import strip_service_declaration
from clio_agent.gact.mcp_app_service_proxy import register_mcp_app_service_routes
from clio_agent.gact.mcp_app_tool_routes import register_app_context_and_tool_routes
from clio_agent.gact.mcp_apps import (
    MCPAppRecord,
    _not_found,
    _registry,
    _resolve_app_tool,
    _resource_payload,
    _run_bound,
    call_tool_result_to_wire,
    read_resource_result_to_wire,
)
from clio_agent.gact.message_submission import accept_message_async
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo, Part, PostMessageRequest
from clio_agent.tools import view_only_results
from clio_agent.tools.mcp_extension_registry import (
    MCP_APP_MIME_TYPE,
    MCP_APPS_PROTOCOL_REVISION,
)

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


def register_mcp_app_routes(app: FastAPI, deps: GactDeps) -> None:
    """Register the capability-bound host and separate-origin sandbox routes."""

    def resolve(sid: str, app_id: str, data_ref: str) -> MCPAppRecord:
        if app.state.sessions.get(sid) is None:
            raise _not_found()
        try:
            return _registry(app).get(sid, app_id, data_ref)
        except KeyError as exc:
            from clio_agent.gact.mcp_app_cleanup import closed_view_error  # noqa: PLC0415

            closed = closed_view_error(app, sid, app_id, data_ref)
            if closed is not None:
                raise closed from exc
            raise _not_found() from exc

    register_mcp_app_service_routes(app, resolve)

    async def ensure_resource(record: MCPAppRecord, *, cancel: Any = None) -> None:
        if record.html is not None:
            return
        result = await _run_bound(
            app,
            record.session_id,
            lambda executor: executor.read_resource(
                record.source_namespace,
                record.resource_uri,
            ),
            request=cancel,
            record=record,
        )
        html, csp, permissions = _resource_payload(result)
        record.html = html
        record.csp = csp
        record.permissions = permissions

    @app.get("/v1/sessions/{sid}/mcp-apps/{app_id}")
    async def get_mcp_app(sid: str, app_id: str, data_ref: str, request: Request) -> Any:
        record = resolve(sid, app_id, data_ref)
        return await view_pending.respond(
            app,
            request,
            sid,
            "descriptor",
            lambda cancel: _descriptor(record, request, sid, app_id, data_ref, cancel),
        )

    async def _descriptor(
        record: MCPAppRecord,
        request: Request,
        sid: str,
        app_id: str,
        data_ref: str,
        cancel: Any,
    ) -> JSONResponse:
        try:
            await ensure_resource(record, cancel=cancel)
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        sandbox_path = (
            f"/v1/sessions/{sid}/mcp-apps/{app_id}/sandbox?{urlencode({'data_ref': data_ref})}"
        )
        try:
            sandbox_url = _sandbox_url(request, sandbox_path, namespace=record.source_namespace)
            service_fields = await service_descriptor_fields(app, request, record)
        except SandboxHostUnavailable as exc:
            raise HTTPException(
                status_code=409,
                detail=ErrorEnvelope(
                    error=ErrorInfo(error=exc.reason, message=str(exc), recoverable=False)
                ).model_dump(exclude_none=True),
            ) from exc
        return JSONResponse(
            {
                "protocol_version": MCP_APPS_PROTOCOL_REVISION,
                "resource": {
                    "uri": record.resource_uri,
                    "mime_type": MCP_APP_MIME_TYPE,
                    "html": record.html,
                    "csp": record.csp,
                    "permissions": record.permissions,
                },
                "tool_input": record.tool_input,
                "tool_result": record.tool_result,
                "sandbox_url": sandbox_url,
                **service_fields,
                # The relay operations whose link the view follows (relay's viewer contract).
                "served": served_operations(app, record),
                "display_mode": record.display_mode,
                "pinned": record.pinned,
            },
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @app.get("/v1/sessions/{sid}/mcp-apps/{app_id}/sandbox")
    async def get_mcp_app_sandbox(
        sid: str, app_id: str, data_ref: str, request: Request
    ) -> HTMLResponse:
        record = resolve(sid, app_id, data_ref)
        if not sandbox_host_matches(request.url.hostname or "", record.source_namespace):
            # Never on the UI's or the API's origin: the view is same-origin with it.
            raise HTTPException(status_code=403, detail="sandbox_host_mismatch")
        await ensure_resource(record, cancel=request)
        origin = _host_origin(request)
        return HTMLResponse(
            _SANDBOX_DOCUMENT,
            headers={
                "Content-Security-Policy": _csp_header(
                    record.csp, origin, await service_csp_sources(app, request, record)
                ),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def _view_tool_call(
        record: MCPAppRecord,
        ids: tuple[str, str],
        requested: str,
        arguments: dict[str, Any],
        cancel: Any,
    ) -> dict[str, Any]:
        sid, app_id = ids

        def call(executor: Any) -> Any:
            full_name = _resolve_app_tool(executor, record, requested)
            # A tool only the view sees keeps a record, not its content (MC-F3).
            definition = executor.get_all_tool_definitions().get(full_name)
            with view_only_results.scope(full_name, definition):
                return executor.call_tool_result(full_name, arguments)

        try:
            result = await _run_bound(app, sid, call, request=cancel, record=record)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        wire, dropped = strip_service_declaration(call_tool_result_to_wire(result))
        if dropped:  # a service is declared only by the result that opens the view
            record_service_reason("service_declaration_ignored", app_instance_id=app_id)
        from clio_agent.gact.mcp_app_closed_views import capture_image_blocks  # noqa: PLC0415

        capture_image_blocks(app, sid, app_id, wire.get("content"), source="tool_result")
        return wire

    @app.post("/v1/sessions/{sid}/mcp-apps/{app_id}/tools/call")
    async def call_mcp_app_tool(sid: str, app_id: str, data_ref: str, request: Request) -> Any:
        record = resolve(sid, app_id, data_ref)
        body = await json_body(request, route="POST MCP App tools/call")
        requested = str(body.get("name") or "").strip()
        arguments = body.get("arguments") or {}
        if not requested or not isinstance(arguments, Mapping):
            raise HTTPException(status_code=422, detail="name and object arguments are required")
        return await view_pending.respond(
            app,
            request,
            sid,
            "tools/call",
            lambda cancel: _view_tool_call(
                record, (sid, app_id), requested, dict(arguments), cancel
            ),
        )

    @app.post("/v1/sessions/{sid}/mcp-apps/{app_id}/resources/read")
    async def read_mcp_app_resource(sid: str, app_id: str, data_ref: str, request: Request) -> Any:
        record = resolve(sid, app_id, data_ref)
        body = await json_body(request, route="POST MCP App resources/read")
        uri = str(body.get("uri") or "").strip()
        if not uri:
            raise HTTPException(status_code=422, detail="uri is required")

        async def read(cancel: Any) -> dict[str, Any]:
            result = await _run_bound(
                app,
                sid,
                lambda executor: executor.read_resource(record.source_namespace, uri),
                request=cancel,
                record=record,
            )
            return read_resource_result_to_wire(result)

        return await view_pending.respond(app, request, sid, "resources/read", read)

    register_app_context_and_tool_routes(app, resolve)
    register_app_look_routes(app, resolve)
    from clio_agent.gact.mcp_app_closed_routes import register_closed_view_routes  # noqa: PLC0415

    register_closed_view_routes(app, resolve)
    register_file_view_routes(app)

    @app.put("/v1/sessions/{sid}/mcp-apps/{app_id}/display-mode")
    async def put_mcp_app_display_mode(
        sid: str, app_id: str, data_ref: str, request: Request
    ) -> dict[str, Any]:
        resolve(sid, app_id, data_ref)
        body = await json_body(request, route="PUT MCP App display mode")
        try:
            record = _registry(app).set_display_mode(
                sid, app_id, data_ref, str(body.get("mode") or "")
            )
        except KeyError as exc:
            raise _not_found() from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        set_saved_display_mode(app, sid, app_id, record.display_mode)  # MA18: reopen restores it
        return {"display_mode": record.display_mode, "pinned": record.pinned}

    @app.post("/v1/sessions/{sid}/mcp-apps/{app_id}/downloads")
    async def post_mcp_app_download(
        sid: str, app_id: str, data_ref: str, request: Request
    ) -> JSONResponse:
        record = resolve(sid, app_id, data_ref)
        body = await json_body(request, route="POST MCP App ui/download-file")
        try:
            saved = await asyncio.to_thread(save_app_download, app, record, body)
        except DownloadRefused as exc:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(error=exc.reason, message=str(exc), recoverable=False)
                ).model_dump(exclude_none=True),
            ) from exc
        return JSONResponse(saved)

    @app.put("/v1/sessions/{sid}/mcp-apps/{app_id}/pin")
    async def put_mcp_app_pin(
        sid: str, app_id: str, data_ref: str, request: Request
    ) -> dict[str, Any]:
        resolve(sid, app_id, data_ref)
        body = await json_body(request, route="PUT MCP App pin")
        pinned = body.get("pinned")
        if not isinstance(pinned, bool):
            raise HTTPException(status_code=422, detail="pinned must be a boolean")
        try:
            record = _registry(app).set_surface_pinned(sid, app_id, data_ref, pinned)
        except KeyError as exc:
            raise _not_found() from exc
        return {"display_mode": record.display_mode, "pinned": record.pinned}

    @app.post("/v1/sessions/{sid}/mcp-apps/{app_id}/messages")
    async def post_mcp_app_message(
        sid: str, app_id: str, data_ref: str, request: Request
    ) -> JSONResponse:
        record = resolve(sid, app_id, data_ref)
        body = await json_body(request, route="POST MCP App ui/message")
        if body.get("role") != "user":
            raise HTTPException(status_code=422, detail="MCP Apps may only submit user messages")
        content = body.get("content") or []
        text = "\n".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, Mapping) and block.get("type") == "text"
        ).strip()
        if not text:
            raise HTTPException(status_code=422, detail="ui/message requires text content")
        reported = stored_app_context(app, sid, record.app_instance_id)
        client_message_id = str(body.get("message_id") or "").strip()
        request_id = str(body.get("request_id") or client_message_id).strip()
        submission = PostMessageRequest(
            parts=[Part(type="text", text=text)],
            client_message_id=client_message_id,
            idempotency_key=(
                f"mcp-app:{record.app_instance_id}:{request_id}" if request_id else ""
            ),
            delivery="auto",
            metadata={
                "mcp_app": {
                    "app_instance_id": record.app_instance_id,
                    "source_server": record.source_namespace or "",
                    "resource_uri": record.resource_uri,
                    "model_context": provenance(reported),
                }
            },
        )
        model_text = text
        if reported and reported.get("context"):
            block = app_context_block(
                app,
                sid,
                server=record.source_namespace or "",
                tool=record.tool_name,
                context=reported["context"],
            )
            model_text = f"{text}\n\n{block}" if block else text
        acknowledgement, status_code = await accept_message_async(
            app,
            deps,
            sid,
            submission.model_copy(update={"metadata": {}}),
            internal_model_text=model_text,
            server_metadata=submission.metadata,
        )
        return JSONResponse(
            {
                "message_id": acknowledgement.message_id,
                "delivery": acknowledgement.delivery,
                "state": acknowledgement.state,
            },
            status_code=status_code,
        )

    @app.delete("/v1/sessions/{sid}/mcp-apps/{app_id}", status_code=204)
    async def close_mcp_app(sid: str, app_id: str, data_ref: str) -> None:
        try:
            record = _registry(app).claim_close(sid, app_id, data_ref)
        except KeyError as exc:
            raise _not_found() from exc
        await close_app_service(app, app_id)  # the route is gone; end its connections
        try:
            await _cleanup_record(app, record)
        except PermissionError as exc:
            _registry(app).restore_close(record)
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except RuntimeError as exc:
            _registry(app).restore_close(record)
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception:
            _registry(app).restore_close(record)
            raise
        _registry(app).finish_close(app_id)
        await asyncio.to_thread(forget_closed_app, app, sid, app_id)
        return None
