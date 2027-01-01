"""What CLIO serves to an external agent on loopback (127.0.0.1:0), in its own process.

A service asks each caller for a token of its own, so the agent's sandbox may reach it
(:data:`clio_agent.runtime.net_targets.SERVED_TO_AGENTS`).
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import Iterator
from typing import Any, Literal

import uvicorn

from clio_agent.runtime.net_targets import SERVED_TO_AGENTS


class EmbeddedServer(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


class LoopbackService:
    """Bind/start/stop lifecycle for an in-process ``127.0.0.1:0`` ASGI service."""

    def __init__(self) -> None:
        self.port = 0
        self._socket: socket.socket | None = None
        self._server: uvicorn.Server | None = None
        self._serve_task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._server is not None and self.port > 0

    async def start_service(
        self, app: Any, *, name_prefix: str, lifespan: Literal["auto", "on", "off"] = "off"
    ) -> int:
        if self._server is not None:
            return self.port
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(64)
        sock.setblocking(False)
        self._socket, self.port = sock, int(sock.getsockname()[1])
        SERVED_TO_AGENTS.add(self.port)
        # The managed HTTP forwarder rewrites only the first request target before
        # pumping bytes. Reconnect per request so every target reaches us in origin form.
        server = EmbeddedServer(
            uvicorn.Config(
                app,
                log_level="error",
                access_log=False,
                lifespan=lifespan,
                headers=[("connection", "close")],
            )
        )
        self._server = server
        self._serve_task = asyncio.create_task(
            server.serve(sockets=[sock]), name=f"{name_prefix}-{self.port}"
        )
        while not server.started and not self._serve_task.done():
            await asyncio.sleep(0.01)
        if not server.started or self._serve_task.done():
            exc: BaseException | None = None
            if self._serve_task.done() and not self._serve_task.cancelled():
                exc = self._serve_task.exception()
            await self.stop_service()
            self.port = 0
            detail = f": {exc}" if exc is not None else ""
            raise RuntimeError(
                f"Loopback service {name_prefix} exited before startup completed{detail}"
            ) from exc
        return self.port

    async def stop_service(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._serve_task is not None:
            try:
                await asyncio.wait_for(self._serve_task, timeout=3.0)
            except asyncio.TimeoutError:
                self._serve_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._serve_task
            except Exception:  # noqa: BLE001
                pass
        if self._socket is not None:
            with contextlib.suppress(OSError):
                self._socket.close()
        SERVED_TO_AGENTS.discard(self.port)
        self._server = self._serve_task = self._socket = None
        self.port = 0
