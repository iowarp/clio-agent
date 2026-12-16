"""Loopback uvicorn servers that run inside the GACT server's loop and leave signals to it."""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import Iterator
from typing import Any, Literal

import uvicorn


class EmbeddedServer(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


class LoopbackService:
    """Shared bind/start/stop lifecycle for embedded loopback ASGI services."""

    def __init__(self) -> None:
        self.port = 0
        self._socket: socket.socket | None = None
        self._server: uvicorn.Server | None = None
        self._serve_task: asyncio.Task[None] | None = None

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
        self._server = EmbeddedServer(
            uvicorn.Config(app, log_level="error", access_log=False, lifespan=lifespan)
        )
        self._serve_task = asyncio.create_task(
            self._server.serve(sockets=[sock]), name=f"{name_prefix}-{self.port}"
        )
        while not self._server.started and not self._serve_task.done():
            await asyncio.sleep(0.01)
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
        if self._socket is not None:
            with contextlib.suppress(OSError):
                self._socket.close()
        self._server = self._serve_task = self._socket = None
