"""Durable user-level MCP configuration routes."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request

from clio_agent.connectors.materialize import CONNECTOR_KEY, in_use
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.routes.mcp_server_specs import stdio_server_spec
from clio_agent.gact.workspaces import default_workspace_root
from clio_agent.runtime.certificates import tls_context
from clio_agent.tools import mcp_prepare
from clio_agent.tools.mcp_config import (
    MCPTransportError,
    spec_from_declaration,
    transport_for,
)
from clio_agent.tools.mcp_durable_oauth import DurableFileTokenStorage
from clio_agent.tools.mcp_probe_hardening import probe_server_context
from clio_agent.tools.mcp_redaction import redact_mcp_error, redact_mcp_spec, redact_mcp_text
from clio_agent.tools.mcp_runtime import make_mcp_client

logger = logging.getLogger(__name__)


def _configuration_name(value: str) -> str:
    """Validate one user-level MCP declaration key."""

    name = str(value or "").strip()
    if not name or len(name) > 128 or any(char in name for char in ("/", "\\", "\x00")):
        raise HTTPException(status_code=422, detail="Invalid MCP configuration name")
    return name


def _configuration_spec(body: dict[str, Any]) -> dict[str, Any]:
    """Normalize a declaration through the public install grammar."""

    replaces = body.get("replaces_plugin_server")
    if replaces is not None and not isinstance(replaces, bool):
        raise HTTPException(422, "replaces_plugin_server must be a boolean")
    spec = _transport_spec(body)
    if replaces:
        spec["replaces_plugin_server"] = True
    return spec


def _transport_spec(body: dict[str, Any]) -> dict[str, Any]:
    """The declaration's transport half."""

    transport_kind = str(body.get("transport") or "stdio").lower()
    connection_only = body.get("connection_only")
    if connection_only is not None and not isinstance(connection_only, bool):
        raise HTTPException(422, "connection_only must be a boolean")
    if connection_only and (body.get("always_load") or body.get("alwaysLoad")):
        raise HTTPException(
            422, "A connection available only through plugins cannot be always loaded"
        )
    if transport_kind == "stdio":
        return {
            **stdio_server_spec(body),
            **({"connection_only": connection_only} if connection_only is not None else {}),
        }
    if transport_kind in {"http", "streamable-http", "sse"}:
        url = body.get("url")
        if not isinstance(url, str) or not url.strip():
            raise HTTPException(status_code=422, detail="http transport requires 'url'")
        parsed = urlsplit(url.strip())
        if (
            parsed.scheme not in {"https", "http"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.fragment
        ):
            raise HTTPException(
                422, "Use an HTTP or HTTPS MCP endpoint without userinfo or a fragment"
            )
        headers = body.get("headers") or {}
        if (
            not isinstance(headers, dict)
            or not all(
                isinstance(key, str)
                and isinstance(value, str)
                and "\n" not in key + value
                and "\r" not in key + value
                for key, value in headers.items()
            )
            or len(headers) > 16
        ):
            raise HTTPException(
                422,
                "Request headers must contain at most 16 single-line name/value pairs",
            )
        spec: dict[str, Any] = {
            "transport": "sse" if transport_kind == "sse" else "http",
            "url": url.strip(),
            "always_load": bool(body.get("always_load") or body.get("alwaysLoad")),
        }
        if headers:
            spec["headers"] = headers
        if connection_only is not None:
            spec["connection_only"] = connection_only
        if body.get("authentication") == "oauth":
            from clio_agent.gact.mcp_auth import managed_oauth  # noqa: PLC0415

            spec["auth"] = managed_oauth()
        return spec
    raise HTTPException(
        status_code=422,
        detail=f"unknown transport: {transport_kind!r} (use stdio|http)",
    )


#: Launchers that download and build the server on its first start (``uvx git+...``
#: can take a minute): the person is waiting on this probe, so it waits that long too.
_FETCHING_LAUNCHERS = frozenset({"uvx", "uv", "npx", "pnpx", "bunx", "pipx"})
_FIRST_START_PROBE_RETRIES = 12


def _find_prepare_error(exc: BaseException) -> Any | None:
    """Locate a ``PrepareError`` anywhere in an exception chain or group."""
    from clio_agent.tools.mcp_prepare import PrepareError  # noqa: PLC0415

    pending: list[BaseException] = [exc]
    seen: set[int] = set()
    while pending and len(seen) < 32:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, PrepareError):
            return current
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        elif current.__context__ is not None:
            pending.append(current.__context__)
    return None


_probe_processes: contextvars.ContextVar[list[Any] | None] = contextvars.ContextVar(
    "clio_mcp_probe_processes", default=None
)
_PROBE_TRACKER_INSTALLED = False


def _install_probe_process_tracker() -> None:
    """Record stdio subprocesses spawned inside a probe so exit codes can be read."""
    global _PROBE_TRACKER_INSTALLED
    if _PROBE_TRACKER_INSTALLED:
        return
    try:
        from mcp.client import stdio as mcp_stdio  # noqa: PLC0415
    except ImportError:
        return
    original: Any = getattr(mcp_stdio, "_create_platform_compatible_process", None)
    if original is None:
        return

    async def _tracked_process(*args: Any, **kwargs: Any) -> Any:
        proc = await original(*args, **kwargs)
        bucket = _probe_processes.get()
        if bucket is not None:
            bucket.append(proc)
        return proc

    mcp_stdio._create_platform_compatible_process = _tracked_process  # type: ignore[attr-defined]  # pyright: ignore[reportPrivateUsage]
    _PROBE_TRACKER_INSTALLED = True


def _first_stderr_line(text: str) -> str:
    """Return the most informative non-empty line from stderr output."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    if lines[0].startswith("Traceback (most recent call last):"):
        return lines[-1]
    return lines[0]


def _structured_probe_error(
    exc: BaseException,
    detail: str,
    private: Mapping[str, Any],
    *,
    stderr_output: str = "",
    exit_code: int | None = None,
) -> dict[str, Any]:
    """Return structured ``{message, code, detail, ...}`` for a failed MCP probe."""
    from clio_agent.tools import start_failure  # noqa: PLC0415

    if (typed := start_failure.describe(exc)) is not None:  # DC5: typed, with the path
        return {
            "message": redact_mcp_text(typed.message, private),
            "code": typed.code,
            "detail": typed.detail,
        }
    prep = _find_prepare_error(exc)
    if prep is not None:
        return {
            "message": redact_mcp_text(str(prep.detail), private),
            "code": str(prep.reason),
            "detail": detail,
        }
    redacted_stderr = redact_mcp_text(stderr_output, private).strip() if stderr_output else ""
    plain = redact_mcp_text(str(exc), private).strip() or detail
    code = type(exc).__name__
    is_closed = plain.lower() in {"connection closed", "eof", "broken pipe"} or (
        "connection closed" in plain.lower()
    )
    if exit_code is not None or (is_closed and redacted_stderr):
        code = "mcp_process_exited"
        summary_line = _first_stderr_line(redacted_stderr)
        if exit_code is not None and summary_line:
            plain = f"Server exited with code {exit_code}: {summary_line}"
        elif exit_code is not None:
            plain = f"Server exited with code {exit_code}."
        elif summary_line:
            plain = summary_line
    result: dict[str, Any] = {
        "message": plain,
        "code": code,
        "detail": detail,
    }
    if exit_code is not None:
        result["exit_code"] = exit_code
    if redacted_stderr:
        result["stderr"] = redacted_stderr
    return result


async def _probe_user_mcp_server(
    spec: Mapping[str, Any], *, details: bool = False, name: str = "configuration"
) -> tuple[list[Any], str | None]:
    """Return live tools and a degraded detail for one saved spec."""
    tools, error, _structured = await _probe_user_mcp_server_result(
        spec, details=details, name=name
    )
    return tools, error


async def _probe_user_mcp_server_result(
    spec: Mapping[str, Any], *, details: bool = False, name: str = "configuration"
) -> tuple[list[Any], str | None, dict[str, Any] | None]:
    """Return live tools, a degraded detail string, and structured error info."""

    transport_spec = dict(spec)
    said: tuple[Path, int, bool] | None = None
    transport: Any = None
    spawned: list[Any] = []
    _install_probe_process_tracker()
    tracker_token = _probe_processes.set(spawned)
    # A read-only check may discover that sign-in is required, but must never
    # register an OAuth client or start consent merely because a list was opened.
    if (
        spec.get("auth")
        and not DurableFileTokenStorage(
            str(in_use(spec).get("url") or ""),
            connection_id=(spec.get("auth") or {}).get("connection_id"),
        ).has_tokens()
    ):
        transport_spec.pop("auth", None)
    if "transport" not in transport_spec:
        transport_spec["transport"] = str(spec.get("type") or "").strip().lower() or (
            "http" if spec.get("url") and not spec.get("command") else "stdio"
        )
    launcher = Path(str(spec.get("command") or "")).name
    fetching = transport_spec["transport"] == "stdio" and launcher in _FETCHING_LAUNCHERS
    normalized = None
    try:
        # One the person named is theirs: what it is given is asked about (shared_sandbox).
        source = "" if name == "configuration" else "user"
        normalized = spec_from_declaration(name, transport_spec, source=source)
        if not normalized.usable:
            raise MCPTransportError("; ".join(normalized.validation_errors))
        if normalized.transport == "stdio" and mcp_prepare.builds_outside_fence():
            # The probe starts the server confined; build its environment first (#1991).
            await asyncio.to_thread(mcp_prepare.provision, normalized.name, normalized)
        # FP-D3: a probed server starts in the conversations' folder, not the launch folder.
        # Off the app loop: a stdio transport composes its fence there.
        transport = await asyncio.to_thread(transport_for, normalized, cwd=default_workspace_root())
        said = _stderr_sink(transport)
        with probe_server_context(
            "", timeout_retries=_FIRST_START_PROBE_RETRIES if fetching else None
        ):
            async with make_mcp_client(transport, server_id="user-configuration-probe") as client:
                tools = await client.list_tools()
        tool_names = [
            tool.model_dump(mode="json", by_alias=True, exclude_none=True)
            if details
            else str(tool.name)
            for tool in tools
        ]
    except Exception as exc:  # noqa: BLE001 - saved configuration remains durable
        # MCP 2 can turn an HTTP failure into a JSON-RPC error without retaining
        # the response. Read only challenge headers without client registration
        # or credentialed redirects. POST-only MCP servers reject GET before
        # authentication; use a harmless protocol ping for that case.
        if spec.get("url"):
            try:
                async with httpx.AsyncClient(
                    timeout=5, follow_redirects=False, verify=tls_context()
                ) as probe:
                    headers = {
                        **dict(spec.get("headers") or {}),
                        "Accept": "application/json, text/event-stream",
                    }
                    async with probe.stream(
                        "GET",
                        str(spec["url"]),
                        headers=headers,
                    ) as response:
                        status = response.status_code
                    if status == 405:
                        async with probe.stream(
                            "POST",
                            str(spec["url"]),
                            headers=headers,
                            json={
                                "jsonrpc": "2.0",
                                "id": "clio-auth-discovery",
                                "method": "ping",
                            },
                        ) as response:
                            status = response.status_code
                    if status == 401:
                        msg = "Sign in or configure the server's required request headers."
                        raw = f"mcp_auth_required: {msg}"
                        return (
                            [],
                            raw,
                            {"message": msg, "code": "mcp_auth_required", "detail": raw},
                        )
            except httpx.HTTPError:
                pass  # The original handshake error is the actionable failure below.
        pending: list[BaseException] = [exc]
        seen: set[int] = set()
        while pending and len(seen) < 32:
            error = pending.pop()
            if id(error) in seen:
                continue
            seen.add(id(error))
            if getattr(getattr(error, "response", None), "status_code", None) == 401:
                msg = "Sign in to use this connection."
                raw = f"mcp_auth_required: {msg}"
                return (
                    [],
                    raw,
                    {"message": msg, "code": "mcp_auth_required", "detail": raw},
                )
            if isinstance(error, BaseExceptionGroup):
                pending.extend(error.exceptions)
            if error.__cause__ is not None:
                pending.append(error.__cause__)
            elif error.__context__ is not None:
                pending.append(error.__context__)
        private = (
            {
                "url": normalized.url,
                "headers": normalized.headers,
                "env": normalized.env,
            }
            if normalized is not None
            else spec
        )
        detail = redact_mcp_error(exc, private)
        exit_code: int | None = None
        for proc in reversed(spawned):
            rc = getattr(proc, "returncode", None)
            if rc is None and callable(getattr(proc, "poll", None)):
                with contextlib.suppress(Exception):
                    rc = proc.poll()
            if rc is None and callable(getattr(proc, "wait", None)):
                with contextlib.suppress(Exception):
                    rc = await asyncio.wait_for(proc.wait(), timeout=0.3)
            if isinstance(rc, int):
                exit_code = rc
                break
        if exit_code is not None:
            detail += f" (exit code {exit_code})"
        output = _stderr_tail(said, transport=transport)
        if output:  # an exited server's own words, not just "Connection closed"
            detail += f"; its server wrote: {redact_mcp_text(output, private)}"
        if fetching and "timed out" in str(exc):
            detail += f" ({launcher} may still be preparing the server on its first start; retry)"
        return (
            [],
            detail,
            _structured_probe_error(
                exc, detail, private, stderr_output=output, exit_code=exit_code
            ),
        )
    finally:
        _probe_processes.reset(tracker_token)
        # A kept-alive stdio transport outlives its client; the probe's server is its own.
        if callable(getattr(transport, "close", None)):
            with contextlib.suppress(Exception):
                await transport.close()
        if said is not None and said[2]:
            with contextlib.suppress(OSError):
                said[0].unlink()

    return tool_names, None, None


#: How much of a failed server's own error output its failure carries.
_STDERR_TAIL_CHARS = 400


def _stderr_sink(transport: Any) -> tuple[Path, int, bool] | None:
    """Send a probed stdio server's error output to the shared sink: ``(file, offset, owned)``.

    A server that exits answers the client only "Connection closed"; what it wrote on
    the way out is why. When ``transport`` already carries the shared
    :class:`~clio_agent.tools.mcp_stderr.MCPLogSink`, record its monotonic offset so
    probing reuses the server's per-run log rather than creating a second file.
    """

    if not hasattr(transport, "log_file"):
        return None
    sink = getattr(transport, "_clio_stderr_sink", None)
    if sink is not None:
        return sink.path, sink.current_offset(), False
    current = transport.log_file
    if isinstance(current, Path):
        return current, current.stat().st_size if current.exists() else 0, False
    if current is not None:
        return None
    from uuid import uuid4  # noqa: PLC0415

    from clio_agent.tools.mcp_stderr import attach_mcp_stderr_sink  # noqa: PLC0415

    attach_mcp_stderr_sink(transport, f"probe-{uuid4().hex[:8]}")
    attached = getattr(transport, "_clio_stderr_sink", None)
    if attached is not None:
        return attached.path, attached.current_offset(), False
    return None


def _stderr_tail(said: tuple[Path, int, bool] | None, *, transport: Any = None) -> str:
    if said is None:
        return ""
    pipe = getattr(transport, "_clio_stderr_pipe", None) if transport is not None else None
    if pipe is not None and isinstance(getattr(pipe, "path", None), Path):
        try:
            text = pipe.path.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                return text[-_STDERR_TAIL_CHARS:]
        except OSError:
            pass
    sink = getattr(transport, "_clio_stderr_sink", None) if transport is not None else None
    if sink is not None:
        return sink.read_since(said[1], max_chars=_STDERR_TAIL_CHARS)
    from clio_agent.tools.mcp_stderr import _SINKS  # noqa: PLC0415

    for candidate in tuple(_SINKS.values()):
        if candidate.path == said[0]:
            return candidate.read_since(said[1], max_chars=_STDERR_TAIL_CHARS)
    try:
        with said[0].open("rb") as handle:
            handle.seek(said[1])
            text = handle.read().decode("utf-8", errors="replace").strip()
    except OSError:
        return ""
    return text[-_STDERR_TAIL_CHARS:]


def _forget_ephemeral_duplicates(app: FastAPI, name: str) -> None:
    """Remove process-only rows now owned by durable configuration."""

    installed = getattr(app.state, "external_mcp_servers", {}) or {}
    duplicates = [
        server_id
        for server_id, info in installed.items()
        if str(info.get("name") or "").strip().casefold() == name.casefold()
        or str(server_id).strip().casefold() == name.casefold()
    ]
    for server_id in duplicates:
        installed.pop(server_id, None)


async def _refresh_agent_tool_gateway(app: FastAPI) -> None:
    """Apply a saved user MCP change to new turns without restarting CLIO."""

    from clio_agent.gact import tool_host  # noqa: PLC0415
    from clio_agent.gact.routes.mcp import invalidate_mcp_inventory  # noqa: PLC0415

    invalidate_mcp_inventory(app)  # the declared half: the saved mcp.yaml
    agent = tool_host.fleet_host(app)
    refresh = getattr(agent, "refresh_declared_mcp_servers", None)
    if not callable(refresh):
        return
    replaced = await asyncio.to_thread(refresh)
    invalidate_mcp_inventory(app)  # the runtime half: the refreshed fleet
    in_flight = [
        task
        for task in (getattr(app.state, "in_flight_turns", {}) or {}).values()
        if isinstance(task, asyncio.Task) and not task.done()
    ]

    async def _retire() -> None:
        if in_flight:
            await asyncio.gather(*in_flight, return_exceptions=True)
        close = getattr(replaced, "close", None)
        if callable(close):
            try:
                await asyncio.to_thread(close)
            except Exception as exc:  # noqa: BLE001 - replacement is already live
                logger.warning("replaced MCP executor retirement failed: %r", exc)

    asyncio.create_task(_retire())


async def _configuration_row(name: str, spec: Mapping[str, Any] | None) -> dict[str, Any]:
    """Shape and live-probe one durable configuration row."""

    if spec is None:
        return {
            "name": name,
            "configured": False,
            "scope": "user",
            "status": "local_fallback",
            "tools": [],
            "tools_count": 0,
            "retryable": False,
        }
    inventory, error = await _probe_user_mcp_server(spec, details=True, name=name)
    tools = [
        str(tool.get("name", "")) if isinstance(tool, dict) else str(tool) for tool in inventory
    ]
    row: dict[str, Any] = {
        "name": name,
        "configured": True,
        "scope": "user",
        "status": "ready"
        if error is None
        else "auth_required"
        if error.startswith("mcp_auth_required:")
        else "degraded",
        "transport": str(spec.get("transport") or "stdio"),
        "spec": redact_mcp_spec(dict(spec)),
        "tools": tools,
        "tool_details": [tool for tool in inventory if isinstance(tool, dict)],
        "tools_count": len(tools),
        "retryable": error is not None,
    }
    if error is not None:
        row["error"] = error
    from clio_agent.tools.mcp_stderr import stderr_log_for_server  # noqa: PLC0415

    stderr_log = stderr_log_for_server(name)
    if stderr_log is not None:
        row["stderr_log"] = stderr_log
    return row


def register_mcp_configuration_routes(app: FastAPI) -> None:
    """Register GET, PUT, and DELETE for durable user MCP declarations."""

    from clio_agent.gact.mcp_user_configuration import (
        McpUserConfigurationError,
        get_user_mcp_server,
        list_user_mcp_servers,
        remove_user_mcp_server,
        set_user_mcp_server,
        user_mcp_labels,
        validate_user_mcp_server_name,
    )
    from clio_agent.gact.routes.mcp_auth import register_mcp_auth_routes, sign_ins

    register_mcp_auth_routes(app)
    from clio_agent.gact.routes.mcp_prepare_routes import register_mcp_prepare_routes

    register_mcp_prepare_routes(app)  # plugin-server reconnect (B3)
    from clio_agent.gact.routes.mcp_logs import register_mcp_log_routes

    register_mcp_log_routes(app)
    from clio_agent.gact.routes.connectors import register_connector_routes

    register_connector_routes(app)  # connectors (CN1 to CN12)

    @app.get("/v1/mcp/configuration")
    async def list_mcp_configuration() -> dict[str, Any]:
        """The services the person saved, without starting them (a row's GET probes it)."""

        try:
            servers = await asyncio.to_thread(list_user_mcp_servers)
            labels = await asyncio.to_thread(user_mcp_labels)
        except McpUserConfigurationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        from clio_schemas.secret_storage import CredentialLocationInfo  # noqa: PLC0415

        from clio_agent.tools.mcp_stderr import stderr_log_for_server  # noqa: PLC0415
        from clio_agent.vault import get_vault  # noqa: PLC0415

        vault = get_vault()
        posture = vault.posture()
        all_secret_names = sorted(vault.list_secret_names())

        def _location(scope: str) -> dict[str, Any]:
            return CredentialLocationInfo(
                backend=posture.active_backend,
                store_label=posture.store_label,
                scope=scope,
                locked=posture.locked,
                policy_locked=posture.policy_locked,
                detail=posture.host_reason if posture.active_backend == "policy_blocked" else "",
                swarm=vault.credential_swarm_info("mcp", signed_in=True),
            ).model_dump(mode="json")

        def _mcp_cred_loc(
            server_name: str, server_spec: Mapping[str, Any]
        ) -> dict[str, Any] | None:
            prefix = f"mcp-secret/{server_name}/"
            secret_keys = [k for k in all_secret_names if k.startswith(prefix)]
            if secret_keys:
                return _location(secret_keys[0])
            url = server_spec.get("url")
            if isinstance(url, str) and url.strip():
                auth_cfg = server_spec.get("auth")
                conn_id = (
                    str(auth_cfg.get("connection_id") or server_name)
                    if isinstance(auth_cfg, Mapping)
                    else server_name
                )
                storage = DurableFileTokenStorage(server_url=url.strip(), connection_id=conn_id)
                if storage.has_tokens():
                    return _location(f"mcp/{conn_id}")
            return None

        return {
            "servers": [
                {
                    "name": name,
                    "label": labels.get(name, name),
                    "configured": True,
                    "scope": "user",
                    "transport": str(spec.get("transport") or "stdio"),
                    "always_load": bool(spec.get("always_load")),
                    "spec": redact_mcp_spec(dict(spec)),
                    **(
                        {"credential_location": cred_loc}
                        if (cred_loc := _mcp_cred_loc(name, spec)) is not None
                        else {}
                    ),
                    **(
                        {"stderr_log": log_info}
                        if (log_info := stderr_log_for_server(name)) is not None
                        else {}
                    ),
                }
                for name, spec in sorted(servers.items())
            ]
        }

    @app.get("/v1/mcp/configuration/{name}")
    async def get_mcp_configuration(name: str) -> dict[str, Any]:
        key = _configuration_name(name)
        try:
            spec = await asyncio.to_thread(get_user_mcp_server, key)
        except McpUserConfigurationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await _configuration_row(key, spec)

    @app.put("/v1/mcp/configuration/{name}")
    async def put_mcp_configuration(name: str, request: Request) -> dict[str, Any]:
        key = _configuration_name(name)
        try:
            validate_user_mcp_server_name(key)
        except McpUserConfigurationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        body = await json_body(request, route="PUT /v1/mcp/configuration/{name}")
        spec = _configuration_spec(body)
        if spec.get("auth"):
            spec["auth"]["connection_id"] = key
        await sign_ins(app).cancel_name(key)
        try:
            saved = await asyncio.to_thread(
                set_user_mcp_server, key, spec, label=str(body.get("name") or key)
            )
        except McpUserConfigurationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        _forget_ephemeral_duplicates(app, key)
        display_name = str(body.get("name") or "").strip()
        if display_name:
            _forget_ephemeral_duplicates(app, display_name)
        await _refresh_agent_tool_gateway(app)
        return await _configuration_row(key, saved)

    @app.delete("/v1/mcp/configuration/{name}")
    async def delete_mcp_configuration(name: str) -> dict[str, Any]:
        key = _configuration_name(name)
        await sign_ins(app).cancel_name(key)
        try:
            previous = await asyncio.to_thread(get_user_mcp_server, key)
            removed = await asyncio.to_thread(remove_user_mcp_server, key)
        except McpUserConfigurationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if removed and previous and previous.get("url") and previous.get("auth"):
            storage = DurableFileTokenStorage(
                str(in_use(previous)["url"]),
                connection_id=previous["auth"].get("connection_id"),
            )
            await asyncio.to_thread(storage.clear)
        # S3: Keep custom connectors and saved MCP servers in one store — removing a
        # saved MCP entry that belongs to a custom connector also removes that connector.
        from clio_agent.gact import connectors_service  # noqa: PLC0415

        linked_id = (
            str(previous.get(CONNECTOR_KEY) or "").strip() if isinstance(previous, Mapping) else ""
        ) or key
        custom_entry = (await asyncio.to_thread(connectors_service.state.all_entries)).get(
            linked_id
        )
        if custom_entry is not None and custom_entry.source == "custom":
            await connectors_service.remove_custom(app, linked_id, remove_saved=False)
        _forget_ephemeral_duplicates(app, key)
        await _refresh_agent_tool_gateway(app)
        return {
            "name": key,
            "configured": False,
            "removed": removed,
            "scope": "user",
            "status": "local_fallback",
            "tools": [],
            "tools_count": 0,
            "retryable": False,
        }
