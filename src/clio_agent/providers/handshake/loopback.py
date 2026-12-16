"""Prove a loopback provider server is not running without connecting to it.

Under WSL2's mirrored networking a connect to a closed loopback port is forwarded to
the Windows host and dropped, so it times out instead of being refused. Every local
provider that is not running (LM Studio, Ollama, llama.cpp, vLLM) then cost the full
connect bound plus the slow-server retry, and the catalog read that waits for them
outlasted the model picker. On Linux the kernel's listener table answers at once, and
the handshake's transport turns a proven absence into the refused connect it stands for.
"""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx

_DEFAULT_PORTS = {"http": 80, "https": 443}
_IPV6_LOOPBACK = "00000000000000000000000001000000"
_LISTEN = "0A"


def _ipv6_loopback_listener(port: int, table: Path = Path("/proc/net/tcp6")) -> bool:
    try:
        text = table.read_text(encoding="ascii")
    except FileNotFoundError:
        return False
    wanted = f"{port:04X}"
    for line in text.splitlines()[1:]:
        fields = line.split()
        address, _, local_port = fields[1].partition(":")
        if fields[3] == _LISTEN and local_port == wanted and address == _IPV6_LOOPBACK:
            return True
    return False


def loopback_server_absent(api_base: str) -> bool:
    """True only when the listener table proves nothing serves a loopback ``api_base``.

    False for a remote host, a platform without a table read, or a table that cannot
    be read: absence is then not proven and the handshake connects as before.
    """

    if not sys.platform.startswith("linux"):
        return False
    parts = urlsplit(api_base)
    host = (parts.hostname or "").lower()
    if host not in {"127.0.0.1", "localhost", "::1"}:
        return False
    try:
        port = parts.port or _DEFAULT_PORTS.get(parts.scheme)
    except ValueError:
        return False
    if port is None:
        return False
    from clio_agent.arc import linux_tcp  # noqa: PLC0415

    try:
        if host == "::1":
            return not _ipv6_loopback_listener(port)
        if linux_tcp.loopback_listener_present(port):
            return False
        return host == "127.0.0.1" or not _ipv6_loopback_listener(port)
    except OSError:
        return False


class ListenerCheckedTransport(httpx.AsyncHTTPTransport):
    """An HTTP transport that refuses a loopback request nothing can be listening for."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if loopback_server_absent(str(request.url)):
            raise httpx.ConnectError(
                "nothing listens on this loopback port (kernel listener table)",
                request=request,
            )
        return await super().handle_async_request(request)


__all__ = ["ListenerCheckedTransport", "loopback_server_absent"]
