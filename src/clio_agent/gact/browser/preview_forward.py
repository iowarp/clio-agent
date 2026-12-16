"""A terminal listener published to one Browser page. No ordinary host client is admitted."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import sys

from clio_agent.gact.browser.settings import BrowserError
from clio_agent.runtime.fence_service import (
    FencedNamespace,
    connect_in_namespace,
    terminal_listener,
)
from clio_agent.runtime.net_forward import _listen, relay_tcp


class PreviewForward:
    """Only socket pairs created by this page's transport can reach the published port."""

    def __init__(self, shell_pid: int, target: FencedNamespace, port: int) -> None:
        self.shell_pid, self.target, self.port = shell_pid, target, port
        self.loop = asyncio.get_running_loop()
        self.listener = _listen("127.0.0.1", 0)
        self.listener.setblocking(False)
        self.address = self.listener.getsockname()
        self.pending: dict[tuple[str, int], socket.socket] = {}
        self.active: dict[asyncio.Task[None], tuple[socket.socket, socket.socket]] = {}
        self.closed = False
        self.loop.add_reader(self.listener, self._accept)

    async def connect(self, timeout: float | None = None) -> socket.socket:
        """Return the trusted end of a TCP pair; the caller never supplies a destination."""
        target = await asyncio.to_thread(terminal_listener, self.shell_pid, self.port)
        if self.closed or target != self.target:
            raise ConnectionError("The published terminal listener has stopped.")
        upstream = await asyncio.to_thread(connect_in_namespace, target, self.port, timeout or 5.0)
        client = socket.socket()
        try:
            if self.closed:
                raise ConnectionError("The preview has closed.")
            # Hold the bound source socket until accept: another localhost process cannot
            # claim its four-tuple. Unsolicited accepts never get an upstream connection.
            client.bind(("127.0.0.1", 0))
            peer = client.getsockname()
            self.pending[peer] = upstream
            client.setblocking(False)
            try:
                await self.loop.sock_connect(client, self.address)
            except BaseException:
                self.pending.pop(peer, None)
                raise
            return client
        except BaseException:
            upstream.close()
            client.close()
            raise

    def _accept(self) -> None:
        try:
            local, peer = self.listener.accept()
        except BlockingIOError:
            return
        remote = self.pending.pop(peer, None)
        if remote is None:
            local.close()
            return
        local.setblocking(True)
        task = self.loop.create_task(asyncio.to_thread(relay_tcp, local, remote))
        self.active[task] = (local, remote)
        task.add_done_callback(self.active.pop)

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.loop.remove_reader(self.listener)
        self.listener.close()
        for sock in self.pending.values():
            sock.close()
        self.pending.clear()
        for pair in self.active.values():
            for sock in pair:
                with contextlib.suppress(OSError):  # already closed by the other end
                    sock.shutdown(socket.SHUT_RDWR)
        if self.active:
            await asyncio.gather(*self.active)

    @classmethod
    async def publish(cls, shell_pid: int, port: int) -> PreviewForward:
        if not sys.platform.startswith("linux"):
            raise BrowserError(
                "preview_unsupported", "Terminal previews require a Linux network namespace."
            )
        target = await asyncio.to_thread(terminal_listener, shell_pid, port)
        if target is None:
            raise BrowserError(
                "preview_listener_not_found",
                f"No listener on port {port} belongs to this terminal's private network.",
            )
        return cls(shell_pid, target, port)
