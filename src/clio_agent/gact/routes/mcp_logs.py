"""Streaming read and run-listing endpoints for MCP server stderr logs.

Exposes the complete, already-redacted per-run stderr logs written by
:mod:`clio_agent.tools.mcp_stderr` over HTTP so remote and local UIs can open
whole logs, stream arbitrary byte ranges (``Range: bytes=...`` -> ``206``), and
browse up to ``MAX_RUN_FILES_PER_SERVER`` (10) historical runs per server.

Server identity is scoped identically to ``GET /v1/mcp/servers`` using the same
``workspace_id`` and ``session_id`` query parameters, including session-mounted
plugin servers (such as ``relay``), user/workspace ``mcp.yaml`` declarations,
and runtime-installed servers.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from clio_agent.gact.agents.resolution import _runtime_workspace_catalog_cwd
from clio_agent.gact.routes.mcp_specs import session_mcp_inventory
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.tools.mcp_stderr import (
    current_run_id,
    list_stderr_runs,
    resolve_stderr_log,
)

#: Chunk size for streamed log responses (no total size cap).
STREAM_CHUNK_BYTES = 64 * 1024
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _error_detail(
    error: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
    recoverable: bool = False,
) -> dict[str, Any]:
    return ErrorEnvelope(
        error=ErrorInfo(
            error=error,
            message=message,
            details=details or {},
            recoverable=recoverable,
        )
    ).model_dump(exclude_none=True)


def _resolve_scoped_server_name(
    app: FastAPI,
    name: str,
    *,
    workspace_id: str = "",
    session_id: str = "",
) -> str:
    """Resolve ``name`` (or row ``id``) within the same server scope as ``/v1/mcp/servers``."""
    installed = getattr(app.state, "external_mcp_servers", None) or {}
    for sid, info in sorted(installed.items()):
        server_name = str(info.get("name") or sid)
        if name in (server_name, sid):
            return server_name

    cwd = _runtime_workspace_catalog_cwd(app, workspace_id=workspace_id, session_id=session_id)
    inventory = session_mcp_inventory(app, cwd=cwd, session_id=session_id)
    for row in inventory.rows:
        row_name = str(row.get("name") or "")
        row_id = str(row.get("id") or "")
        if row_name and name in (row_name, row_id):
            return row_name

    try:
        from clio_agent.tools.gateway import list_capabilities  # noqa: PLC0415

        bundled_names = {
            str(tool.get("server") or "") for tool in list_capabilities() if tool.get("server")
        }
        for srv in sorted(bundled_names):
            if name in (srv, f"mcp_{srv}"):
                return srv
    except Exception:  # noqa: BLE001
        pass

    raise HTTPException(
        status_code=404,
        detail=_error_detail(
            "not_found",
            f"no MCP server: {name}",
            details={"server": name, "workspace_id": workspace_id, "session_id": session_id},
        ),
    )


def _parse_byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Parse one HTTP ``Range: bytes=...`` header into inclusive ``(start, end)``."""
    if header is None:
        return None
    match = _RANGE_RE.match(header.strip())
    if match is None or (not match.group(1) and not match.group(2)):
        raise HTTPException(
            status_code=416,
            detail=_error_detail("range_not_satisfiable", "Use one bytes=start-end range"),
            headers={"Content-Range": f"bytes */{size}"},
        )
    if size <= 0:
        raise HTTPException(
            status_code=416,
            detail=_error_detail("range_not_satisfiable", "Range not satisfiable for empty log"),
            headers={"Content-Range": "bytes */0"},
        )
    first, last = match.groups()
    if not first:
        suffix = int(last)
        if suffix <= 0:
            raise HTTPException(
                status_code=416,
                detail=_error_detail("range_not_satisfiable", "Range not satisfiable"),
                headers={"Content-Range": f"bytes */{size}"},
            )
        start, end = max(0, size - suffix), size - 1
    else:
        start = int(first)
        end = min(size - 1, int(last)) if last else size - 1
    if start >= size or start > end:
        raise HTTPException(
            status_code=416,
            detail=_error_detail("range_not_satisfiable", "Range not satisfiable"),
            headers={"Content-Range": f"bytes */{size}"},
        )
    return start, end


async def _stream_file_range(path: Path, start: int, length: int) -> AsyncIterator[bytes]:
    """Stream ``length`` bytes starting at ``start`` from ``path`` in fixed chunks."""
    if length <= 0:
        return
    handle = await asyncio.to_thread(path.open, "rb")
    try:
        if start > 0:
            await asyncio.to_thread(handle.seek, start)
        remaining = length
        while remaining > 0:
            chunk = await asyncio.to_thread(handle.read, min(STREAM_CHUNK_BYTES, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        with contextlib.suppress(OSError):
            await asyncio.to_thread(handle.close)


def _resolve_log_or_raise(
    app: FastAPI,
    name: str,
    *,
    run_id: str,
    workspace_id: str,
    session_id: str,
) -> tuple[str, str, Path, int]:
    """Resolve scoped server name, run_id, log path, and byte size (blocking)."""
    server_name = _resolve_scoped_server_name(
        app, name, workspace_id=workspace_id, session_id=session_id
    )
    try:
        resolved = resolve_stderr_log(server_name, run_id=run_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=_error_detail(
                "invalid_run_id",
                str(exc),
                details={"server": server_name, "run_id": run_id},
            ),
        ) from None
    if resolved is None:
        raise HTTPException(
            status_code=404,
            detail=_error_detail(
                "mcp_stderr_log_not_found",
                f"no stderr log found for MCP server {server_name!r}",
                details={"server": server_name, "run_id": run_id or None},
                recoverable=True,
            ),
        )
    resolved_run_id, log_path = resolved
    try:
        size = log_path.stat().st_size
    except OSError:
        raise HTTPException(
            status_code=404,
            detail=_error_detail(
                "mcp_stderr_log_not_found",
                f"stderr log no longer exists for MCP server {server_name!r}",
                details={"server": server_name, "run_id": resolved_run_id},
                recoverable=True,
            ),
        ) from None
    return server_name, resolved_run_id, log_path, size


def register_mcp_log_routes(app: FastAPI) -> None:
    """Register MCP server stderr log run-listing and streaming read routes."""

    @app.get("/v1/mcp/servers/{name}/logs")
    async def list_mcp_server_logs(
        name: str,
        workspace_id: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        """List kept stderr log runs (up to 10, newest first) for one scoped MCP server."""
        server_name = await asyncio.to_thread(
            _resolve_scoped_server_name,
            app,
            name,
            workspace_id=workspace_id,
            session_id=session_id,
        )
        runs = await asyncio.to_thread(list_stderr_runs, server_name)
        return {
            "server": server_name,
            "current_run_id": current_run_id(server_name),
            "runs": runs,
        }

    @app.head("/v1/mcp/servers/{name}/log")
    async def head_mcp_server_log(
        name: str,
        run_id: str = "",
        workspace_id: str = "",
        session_id: str = "",
    ) -> Response:
        """Return size and range headers for one scoped MCP server's redacted stderr log."""
        server_name, resolved_run_id, _log_path, size = await asyncio.to_thread(
            _resolve_log_or_raise,
            app,
            name,
            run_id=run_id,
            workspace_id=workspace_id,
            session_id=session_id,
        )
        return Response(
            status_code=200,
            headers={
                "Content-Type": "text/plain; charset=utf-8",
                "Content-Length": str(size),
                "Accept-Ranges": "bytes",
                "Cache-Control": "no-store",
                "X-MCP-Server": server_name,
                "X-MCP-Run-Id": resolved_run_id,
            },
        )

    @app.get("/v1/mcp/servers/{name}/log")
    async def get_mcp_server_log(
        name: str,
        request: Request,
        run_id: str = "",
        workspace_id: str = "",
        session_id: str = "",
    ) -> Response:
        """Stream the full redacted stderr log (or requested byte range) with no size cap."""
        server_name, resolved_run_id, log_path, size = await asyncio.to_thread(
            _resolve_log_or_raise,
            app,
            name,
            run_id=run_id,
            workspace_id=workspace_id,
            session_id=session_id,
        )
        span = _parse_byte_range(request.headers.get("range"), size)
        headers: dict[str, str] = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-store",
            "X-MCP-Server": server_name,
            "X-MCP-Run-Id": resolved_run_id,
        }
        if span is None:
            start, length, status_code = 0, size, 200
        else:
            start, end = span
            length = end - start + 1
            status_code = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        headers["Content-Length"] = str(length)
        return StreamingResponse(
            _stream_file_range(log_path, start, length),
            status_code=status_code,
            media_type="text/plain; charset=utf-8",
            headers=headers,
        )
