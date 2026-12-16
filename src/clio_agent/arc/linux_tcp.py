"""Read Linux's live TCP listeners from ``/proc/net`` instead of probing with a connect.

A connect probe treats ``ECONNREFUSED`` as "nobody listens". Under WSL2's mirrored
networking a connect to a closed loopback port is forwarded to the Windows host and
dropped, so it times out instead of being refused, and absence can never be proven.
The kernel's own table answers in both cases and costs no ephemeral port.
"""

from __future__ import annotations

from pathlib import Path

_LISTEN = "0A"
# Local addresses that accept a connect to 127.0.0.1: loopback and the wildcard,
# in /proc's little-endian hex for IPv4 and as IPv6 (a dual-stack ``::`` listener
# also serves IPv4).
_LOOPBACK_REACHABLE = frozenset(
    {
        "0100007F",
        "00000000",
        "00000000000000000000000000000000",
        "0000000000000000FFFF00000100007F",
    }
)
_TABLES = (Path("/proc/net/tcp"), Path("/proc/net/tcp6"))


def loopback_listener_present(port: int, tables: tuple[Path, ...] = _TABLES) -> bool:
    """True when a socket in LISTEN state accepts connects to ``127.0.0.1:port``.

    Raises:
        OSError: a table cannot be read, so absence is not proven.
    """
    wanted = f"{port:04X}"
    for index, table in enumerate(tables):
        try:
            text = table.read_text(encoding="ascii")
        except FileNotFoundError:
            if index == 0:
                raise
            continue  # a kernel without IPv6 has no tcp6 table and so no IPv6 listener
        for line in text.splitlines()[1:]:
            fields = line.split()
            address, _, local_port = fields[1].partition(":")
            if fields[3] == _LISTEN and local_port == wanted and address in _LOOPBACK_REACHABLE:
                return True
    return False


__all__ = ["loopback_listener_present"]
