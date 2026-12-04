"""CLIO's own answer for a fenced server's loopback address it could not publish.

A fenced server's in-fence ``127.0.0.1:<port>`` cannot be reached from this computer; only
the host listener :class:`~clio_agent.runtime.fence_loopback.LoopbackPublisher` binds for it
can. When publishing a port the server listens on fails (a host listener that cannot be
bound, a socket table that cannot be read), handing out the server's own address would give
the person or the agent a link that only times out. Instead the publisher answers the agent
with the error (``ERR <port> <notice port> <reason>``) and opens a page on a fresh
``127.0.0.1`` port that says, in CLIO's words, which address could not be published and why.
The agent gives out that page's address and adds the same words to the server's message.
"""

from __future__ import annotations

import contextlib
import html
import logging
import socket
import threading
from dataclasses import dataclass

logger = logging.getLogger(__name__)

_REASON_CHARS = 300
_REQUEST_BYTES = 65536
#: How long a connected client has to send its request line; a browser sends it at once.
_REQUEST_S = 10.0


def reason_text(exc: BaseException) -> str:
    """``exc`` as one line of ASCII, which the control protocol carries."""

    text = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    text = " ".join(text.encode("ascii", "replace").decode("ascii").split())
    return text[:_REASON_CHARS]


def server_name(identity: str) -> str:
    """The declared name in a :func:`~clio_agent.runtime.fence_ownership.server_identity`."""

    parts = identity.split("\0")
    return parts[-2] if len(parts) >= 3 and parts[-2] else ""


def refuse(conn: socket.socket, reason: str) -> None:
    """Tell an agent the publisher will not serve why, then close its connection."""

    with contextlib.suppress(OSError):  # it is gone: its own read ends with the close
        conn.sendall(f"REFUSED {reason}\n".encode("ascii", "replace"))
    conn.close()


@dataclass
class _Page:
    listener: socket.socket
    body: bytes

    @property
    def port(self) -> int:
        return self.listener.getsockname()[1]


class NoticePages:
    """The notice pages of the ports a publisher could not publish, one per server and port."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pages: dict[tuple[str, int], _Page] = {}

    def failed(self, token: str, identity: str, port: int, exc: BaseException) -> str:
        """The ``ERR`` answer for the server ``token``'s ``port``, showing its notice page."""

        reason = reason_text(exc)
        notice = self._show(token, port, _body(server_name(identity), port, reason))
        logger.warning(
            "fence loopback publish failed reason=publish_error port=%s notice_port=%s "
            "server=%s error=%s",
            port,
            notice,
            server_name(identity) or "-",
            reason,
            exc_info=exc,
        )
        return f"ERR {port} {notice} {reason}"

    def withdraw(self, token: str, port: int) -> None:
        """Close the notice page of ``port``, which is now published."""

        with self._lock:
            page = self._pages.pop((token, port), None)
        if page is not None:
            page.listener.close()

    def _show(self, token: str, port: int, body: bytes) -> int:
        """The host port of the notice page for ``(token, port)``; 0 when none could open."""

        with self._lock:
            page = self._pages.get((token, port))
            if page is not None:
                page.body = body
                return page.port
            try:
                listener = socket.create_server(("127.0.0.1", 0))
            except OSError as exc:
                logger.warning(
                    "fence loopback notice unavailable reason=notice_bind_error port=%s error=%r",
                    port,
                    exc,
                )
                return 0
            page = _Page(listener, body)
            self._pages[(token, port)] = page
        threading.Thread(target=self._accept, args=(page,), daemon=True).start()
        return page.port

    def _accept(self, page: _Page) -> None:
        while True:
            try:
                conn, _peer = page.listener.accept()
            except OSError:
                return  # withdrawn
            threading.Thread(target=_answer, args=(conn, page.body), daemon=True).start()


def _answer(conn: socket.socket, body: bytes) -> None:
    with conn, contextlib.suppress(OSError):  # the client went away
        conn.settimeout(_REQUEST_S)
        request = b""
        while b"\r\n\r\n" not in request and len(request) < _REQUEST_BYTES:
            chunk = conn.recv(4096)
            if not chunk:
                break
            request += chunk
        head = (
            "HTTP/1.1 502 Bad Gateway\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        conn.sendall(head if request.startswith(b"HEAD ") else head + body)


def _body(name: str, port: int, reason: str) -> bytes:
    server = f"The MCP server <b>{html.escape(name)}</b>" if name else "An MCP server"
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>CLIO could not publish this address</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:44rem;margin:3rem auto;"
        "padding:0 1rem;line-height:1.5;color:#1f2328}code,pre{background:#f6f8fa;"
        "padding:.1rem .3rem;border-radius:4px}pre{padding:.6rem;white-space:pre-wrap}"
        "</style></head><body>"
        "<h1>CLIO could not publish this address</h1>"
        f"<p>{server} gave out its local address <code>127.0.0.1:{port}</code>. It is inside "
        "the server's network fence, which this computer cannot reach directly, and CLIO "
        "could not publish it here:</p>"
        f"<pre>{html.escape(reason)}</pre>"
        "<p>CLIO gave out this page's address in its place, so the link says why instead of "
        "timing out. Ask again to retry; CLIO's log records the failure as "
        "<code>fence loopback publish failed</code>.</p>"
        "</body></html>"
    ).encode("utf-8")
