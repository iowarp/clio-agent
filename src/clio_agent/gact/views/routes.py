"""The routes of plugin pages.

The app makes, renews and closes an opening on the workspace's authenticated routes, and
answers there whether a host may be added. The routes of
:data:`~clio_agent.gact.views.policy.VIEW_ROUTE` take no token: the frame loads the outer
document and the plugin's files from two that only read and never redirect, and the engine
reports to the third what it blocked.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from starlette.requests import ClientDisconnect

from clio.host import Capability
from clio_agent.gact.request_disconnect import while_connected
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.gact.views.access import access_questions
from clio_agent.gact.views.capabilities import allow_for_page, page_capabilities
from clio_agent.gact.views.changes import watch_views
from clio_agent.gact.views.contract import (
    ViewAccessAnswer,
    ViewHostAnswer,
    ViewOpeningRefusal,
    ViewOpeningRequest,
)
from clio_agent.gact.views.data import read_data
from clio_agent.gact.views.direct_save import save_file
from clio_agent.gact.views.file_reads import read_file
from clio_agent.gact.views.frame_document import SCRIPT_SOURCE, STYLE_SOURCE, frame_document
from clio_agent.gact.views.hosts import blocked_hosts, host_questions, reachable_hosts
from clio_agent.gact.views.openings import OpenView, open_view, view_openings
from clio_agent.gact.views.page_files import content_response, file_response, media_type
from clio_agent.gact.views.page_packages import document_with_imports, served_file
from clio_agent.gact.views.page_source import PageSourceError, is_current
from clio_agent.gact.views.page_tools import call_tool, deliver_action
from clio_agent.gact.views.policy import (
    frame_headers,
    page_address,
    page_headers,
    report_address,
    service_address,
)
from clio_agent.gact.views.proposals import proposals, register_proposal_routes
from clio_agent.gact.views.protocol import PageCapability, ViewErrorReason, ViewProtocolError
from clio_agent.gact.views.viewer_routes import register_viewer_routes
from clio_agent.plugin_host.reach import Reach

__all__ = ["register_view_routes"]

#: What an engine sends a report as; nothing else is read.
_REPORT_TYPES = frozenset({"application/csp-report", "application/reports+json"})
MAX_REPORT_BYTES = 64 * 1024

_STATUS = {
    ViewOpeningRefusal.view_plugin_off: 409,
    ViewOpeningRefusal.view_not_found: 404,
    ViewOpeningRefusal.view_needs_conversation: 409,
    ViewOpeningRefusal.view_file_not_found: 404,
    ViewOpeningRefusal.view_file_not_matched: 422,
    ViewOpeningRefusal.view_page_missing: 404,
    ViewOpeningRefusal.view_address_unsupported: 400,
    ViewOpeningRefusal.view_packages_preparing: 409,
    ViewOpeningRefusal.view_packages_failed: 502,
}


#: What a file, a data function or a tool answers with when it cannot give what the page asked for.
_READ_STATUS = {
    ViewErrorReason.invalid_request: 422,
    ViewErrorReason.too_large: 413,
    ViewErrorReason.not_declared: 404,
    ViewErrorReason.not_found: 404,
    ViewErrorReason.file_changed: 412,
    ViewErrorReason.off: 403,
    ViewErrorReason.refused: 403,
    ViewErrorReason.read_only: 403,
    ViewErrorReason.cancelled: 409,
    ViewErrorReason.timed_out: 504,
    ViewErrorReason.plugin_failed: 502,
    ViewErrorReason.plugin_stopped: 502,
    ViewErrorReason.unavailable: 503,
}


def _error(status: int, code: str, message: str, detail: str = "", **more: Any) -> HTTPException:
    details = {**more, **({"detail": detail} if detail else {})}
    return HTTPException(
        status_code=status,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=code, message=message, details=details, recoverable=False)
        ).model_dump(exclude_none=True),
    )


def _unread(exc: ViewProtocolError) -> HTTPException:
    return _error(_READ_STATUS.get(exc.reason, 500), exc.reason.value, str(exc), exc.detail)


def _refusal(reason: ViewOpeningRefusal, message: str, **more: Any) -> HTTPException:
    return _error(_STATUS[reason], reason.value, message, **more)


def _closed() -> HTTPException:
    return _error(
        404,
        ViewErrorReason.view_closed.value,
        "This view was closed, or its plugin was turned off. Open it again.",
    )


def _service(request: Request) -> str:
    """This service's address as the app reached it, which is where the frame loads from."""
    address = service_address(request.url.scheme, request.headers.get("host", ""))
    if address is None:
        raise _refusal(
            ViewOpeningRefusal.view_address_unsupported,
            "A plugin's page cannot be shown at an IPv6 address such as [::1]. Open CLIO at "
            "localhost, 127.0.0.1 or a host name.",
        )
    return address


async def _decoded[Body: (ViewOpeningRequest, ViewHostAnswer, ViewAccessAnswer)](
    model: type[Body], request: Request
) -> Body:
    try:
        return model.decode(await request.json())
    except ViewProtocolError as exc:
        raise _error(422, exc.reason.value, str(exc)) from exc
    except ValueError as exc:
        raise _error(422, "invalid_request", "The body is not JSON.") from exc


async def _json(request: Request) -> Any:
    try:
        return await request.json()
    except ValueError as exc:
        raise _error(422, "invalid_request", "The body is not JSON.") from exc


def register_view_routes(app: FastAPI) -> None:
    """Register the opening routes, the two a frame loads, and the list of viewers."""

    register_viewer_routes(app)

    async def current(opening: str) -> OpenView:
        view = await asyncio.to_thread(view_openings(app).get, app, opening)
        if view is None:
            raise _closed()
        return view

    @app.post("/v1/workspaces/{workspace}/views/openings", status_code=201)
    async def create_view_opening(workspace: str, request: Request) -> dict[str, Any]:
        _service(request)
        if app.state.workspaces.get(workspace) is None:
            raise _error(404, "not_found", f"workspace not found: {workspace}")
        body = await _decoded(ViewOpeningRequest, request)
        try:
            view = await open_view(app, workspace, body)
        except PageSourceError as exc:
            raise _refusal(exc.reason, str(exc), **exc.details) from exc
        except LookupError as exc:
            raise _error(404, "not_found", str(exc)) from exc
        watch_views(app)
        return view.opening.encode()

    async def of_workspace(workspace: str, opening: str) -> OpenView:
        view = await current(opening)
        if view.opening.workspace_id != workspace:
            raise _closed()
        return view

    @app.get("/v1/workspaces/{workspace}/views/openings/{opening}/file")
    async def read_view_file(workspace: str, opening: str, request: Request) -> Response:
        view = await of_workspace(workspace, opening)
        headers = request.headers
        try:
            return await read_file(
                app,
                view,
                request.query_params,
                span=headers.get("range", ""),
                version=headers.get("if-match", "").strip('"'),
            )
        except ViewProtocolError as exc:
            raise _unread(exc) from exc

    @app.put("/v1/workspaces/{workspace}/views/openings/{opening}/file")
    async def save_view_file(workspace: str, opening: str, request: Request) -> dict[str, Any]:
        """A page saves the person's edits by itself (``clio/file/save``)."""
        view = await of_workspace(workspace, opening)
        version = request.headers.get("if-match", "").strip('"')
        try:
            saved = await save_file(
                app, view, request.query_params, version=version, body=request.stream()
            )
        except ViewProtocolError as exc:
            raise _unread(exc) from exc
        return saved.encode()

    @app.post("/v1/workspaces/{workspace}/views/openings/{opening}/data/{name}")
    async def read_view_data(workspace: str, opening: str, name: str, request: Request) -> Response:
        view = await of_workspace(workspace, opening)
        body = await _json(request)
        known = request.headers.get("if-none-match", "")
        try:
            return await while_connected(request, read_data(app, view, name, body, known=known))
        except ViewProtocolError as exc:
            raise _unread(exc) from exc
        except ClientDisconnect as exc:
            raise _error(409, ViewErrorReason.cancelled.value, f"{name} was stopped.") from exc

    @app.post("/v1/workspaces/{workspace}/views/openings/{opening}/tools/{name}")
    async def call_view_tool(
        workspace: str, opening: str, name: str, request: Request
    ) -> dict[str, Any]:
        view = await of_workspace(workspace, opening)
        try:
            return await call_tool(app, view, request, name, await _json(request))
        except ViewProtocolError as exc:
            raise _unread(exc) from exc

    @app.post("/v1/workspaces/{workspace}/views/openings/{opening}/action")
    async def deliver_view_action(workspace: str, opening: str, request: Request) -> dict[str, Any]:
        view = await of_workspace(workspace, opening)
        try:
            return await deliver_action(app, view, request, await _json(request))
        except ViewProtocolError as exc:
            raise _unread(exc) from exc

    register_proposal_routes(app, of_workspace, _json, _unread)

    @app.post("/v1/workspaces/{workspace}/views/openings/{opening}/renew")
    async def renew_view_opening(workspace: str, opening: str) -> dict[str, Any]:
        """Another lease, and whether the page is of the plugin's version that is in use now."""
        await of_workspace(workspace, opening)
        view = await asyncio.to_thread(view_openings(app).renew, app, opening)
        if view is None:
            raise _closed()
        current = await asyncio.to_thread(is_current, app, view.source)
        return {"lease_seconds": view.opening.lease_seconds, "current": current}

    @app.delete("/v1/workspaces/{workspace}/views/openings/{opening}", status_code=204)
    async def close_view_opening(workspace: str, opening: str) -> Response:
        view = await asyncio.to_thread(view_openings(app).get, app, opening)
        if view is not None and view.opening.workspace_id != workspace:
            raise _closed()
        view_openings(app).close(opening)
        proposals(app).close(opening)
        host_questions(app).close(app, opening)
        return Response(status_code=204)

    @app.post("/v1/workspaces/{workspace}/views/openings/{opening}/hosts", status_code=204)
    async def answer_view_host(workspace: str, opening: str, request: Request) -> Response:
        await of_workspace(workspace, opening)
        body = await _decoded(ViewHostAnswer, request)
        known = await asyncio.to_thread(
            host_questions(app).answer,
            app,
            opening,
            Reach(body.host, method=body.method, sign_in=body.sign_in),
            allow=body.allow,
        )
        if not known:
            raise _error(404, "not_found", f"Nobody is asking about {body.host}.")
        return Response(status_code=204)

    @app.post("/v1/workspaces/{workspace}/views/openings/{opening}/access", status_code=204)
    async def answer_view_access(workspace: str, opening: str, request: Request) -> Response:
        await of_workspace(workspace, opening)
        body = await _decoded(ViewAccessAnswer, request)
        asked = access_questions(app).answer(
            opening,
            allow=body.allow,
            file=body.file,
            capability=body.capability,
            sign_in=body.sign_in,
        )
        if not asked:
            raise _error(404, "not_found", "Nobody is asking about this view's plugin.")
        return Response(status_code=204)

    @app.post("/v1/workspaces/{workspace}/views/openings/{opening}/capabilities/{capability}")
    async def allow_view_capability(
        workspace: str, opening: str, capability: PageCapability, request: Request
    ) -> dict[str, Any]:
        """Whether the page may use it. Answered once the person has, when they are asked."""
        view = await of_workspace(workspace, opening)
        withdrawn = threading.Event()
        work = asyncio.to_thread(allow_for_page, app, view, Capability(capability.value), withdrawn)
        try:
            return {"allowed": await while_connected(request, work)}
        except ClientDisconnect as exc:
            raise _error(409, ViewErrorReason.cancelled.value, "The page went.") from exc
        finally:
            withdrawn.set()

    @app.post("/v1/views/{opening}/report", status_code=204)
    async def view_report(opening: str, request: Request) -> Response:
        view = await current(opening)
        kind = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if kind not in _REPORT_TYPES:
            raise _error(415, "invalid_request", "This takes a content policy report only.")
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_REPORT_BYTES:
                raise _error(413, "too_large", "The report is too large.")
        try:
            hosts = blocked_hosts(body)
        except ValueError as exc:
            raise _error(422, "invalid_request", str(exc)) from exc
        # Nobody looks at a page that is drawn for an export, so nobody is asked about it.
        if hosts and view.loaded is None:
            service = _service(request)
            await asyncio.to_thread(host_questions(app).report, app, view, hosts, service=service)
        return Response(status_code=204)

    @app.get("/v1/views/{opening}/frame")
    async def view_frame(opening: str, request: Request) -> Response:
        view = await current(opening)
        service = _service(request)
        address = page_address(service, opening)
        return HTMLResponse(
            frame_document(
                opening=opening,
                page=address + quote(view.source.entry),
                title=view.opening.title,
            ),
            headers=frame_headers(
                address,
                report=report_address(service, opening),
                script=SCRIPT_SOURCE,
                style=STYLE_SOURCE,
            ),
        )

    @app.get("/v1/views/{opening}/page/{path:path}")
    async def view_page(opening: str, path: str, request: Request) -> Response:
        view = await current(opening)
        service = _service(request)

        def read() -> tuple[Path | None, bytes | None, dict[str, str]]:
            hosts = reachable_hosts(
                app,
                *view.source.plugin,
                view.source.network,
                service=service,
                session_id=view.opening.session_id or "",
            )
            live = view.loaded is None and Capability.live_connections in page_capabilities(
                app, view.source.plugin, view.source.capabilities, view.opening.session_id
            )
            target, document, imports = served_file(view, path), None, ""
            if target is not None and view.npm is not None and path == view.source.entry:
                document, imports = document_with_imports(view, path, target.read_bytes())
            return (
                target,
                document,
                page_headers(
                    page_address(service, opening),
                    hosts,
                    report=report_address(service, opening),
                    live=live,
                    imports=imports,
                ),
            )

        target, document, headers = await asyncio.to_thread(read)
        if target is None:
            return Response("Not found", status_code=404, headers=headers)
        if view.loaded is not None:
            view.loaded.add(path)
        if document is not None:
            return content_response(request, document, media_type(target), headers)
        return await asyncio.to_thread(file_response, request, target, headers)
