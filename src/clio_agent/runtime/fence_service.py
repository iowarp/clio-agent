"""Reach a declared loopback port inside a fenced child's network namespace (Linux).

The Linux fence runs each confined child in its own network namespace, so a port a fenced
MCP server binds on ``127.0.0.1`` belongs to that namespace's loopback, not the host's. CLIO
reaches such a port (an MCP App's declared service) by dialing it from inside the namespace:
a short helper joins the user namespace that owns the network namespace (this user created
it, so no privilege is needed), then the network namespace, connects to
``127.0.0.1:<port>`` and passes the connected socket back over a socket pair.

Nothing listens anywhere: the helper dials only the one port it is given, and the socket it
returns is the only way in. The namespace is one of CLIO's own descendants': the one whose
processes carry the serving child's :data:`FENCE_CHILD_VARIABLE` and that listens on the
port, or, when the serving child is not known, the only fenced namespace listening on it.
"""

from __future__ import annotations

import errno
import logging
import os
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: Names a fenced child's egress channel in its environment, so its namespace can be found.
FENCE_CHILD_VARIABLE = "CLIO_FENCE_CHILD"

_HELPER_EXIT_S = 5.0

# Joins the namespace's owning user namespace (NS_GET_USERNS) and the namespace, then dials.
_HELPER = r"""
import errno, fcntl, os, socket, sys
pid, inode, port, fd = (int(value) for value in sys.argv[1:5])
back = socket.socket(fileno=fd)
try:
    net = os.open(f"/proc/{pid}/ns/net", os.O_RDONLY)
    if os.fstat(net).st_ino != inode:
        raise OSError(errno.ESRCH, "the namespace is gone")
    owner = fcntl.ioctl(net, 0xB701)
    if os.fstat(owner).st_ino != os.stat("/proc/self/ns/user").st_ino:
        os.setns(owner, os.CLONE_NEWUSER)
    os.setns(net, os.CLONE_NEWNET)
    conn = socket.create_connection((sys.argv[6], port), timeout=float(sys.argv[5]))
except OSError as exc:
    back.sendall(b"E%d" % (exc.errno or errno.EIO))
else:
    socket.send_fds(back, [b"K"], [conn.fileno()])
"""


@dataclass(frozen=True)
class FencedNamespace:
    """A fenced child's network namespace: one process in it, and the namespace's inode."""

    pid: int
    inode: int
    ipv6: bool = False


def fenced_services_possible() -> bool:
    """Whether a launched server's loopback can be out of the host's direct reach.

    That is an active Linux fence (a network namespace of its own), or Windows' MXC fence
    with a server behind CLIO's loopback agent (:mod:`clio_agent.runtime.fence_loopback`).
    """

    if sys.platform == "win32":
        from clio_agent.runtime.fence_loopback import publishing_active  # noqa: PLC0415

        return publishing_active()
    if not sys.platform.startswith("linux"):
        return False
    from clio_agent.runtime.sandbox import fence_enforced  # noqa: PLC0415 - import cycle

    return fence_enforced()


def _net_inode(pid: int | str) -> int | None:
    try:
        return os.stat(f"/proc/{pid}/ns/net").st_ino
    except OSError:
        return None


def _carries(pid: int, child_id: str) -> bool:
    try:
        environ = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return False
    return f"{FENCE_CHILD_VARIABLE}={child_id}".encode() in environ.split(b"\0")


def _is_loopback(address: str) -> bool:
    """Whether a ``/proc/net/tcp{,6}`` local address is loopback or any-address."""

    address = address.upper()
    if len(address) == 8:  # IPv4, little-endian: 127.x.x.x ends in 7F
        return address.endswith("7F") or address == "00000000"
    ipv4_mapped = address.startswith("0000000000000000FFFF0000")
    return address in {"0" * 32, "0" * 24 + "01000000"} or (
        ipv4_mapped and _is_loopback(address[24:])
    )


def _dial_address(address: str) -> str:
    """The address to dial for a loopback/any-address ``/proc/net/tcp{,6}`` local address."""

    raw = bytes.fromhex(address)
    if sys.byteorder == "little":  # the kernel prints each 32-bit word in host order
        raw = b"".join(raw[at : at + 4][::-1] for at in range(0, len(raw), 4))
    if len(raw) == 16 and raw[:12] == b"\0" * 10 + b"\xff\xff":
        raw = raw[12:]  # IPv4-mapped
    if len(raw) == 4:
        return "127.0.0.1" if raw == b"\0" * 4 else socket.inet_ntop(socket.AF_INET, raw)
    return "::1" if raw == b"\0" * 16 else socket.inet_ntop(socket.AF_INET6, raw)


def listening_addresses(table: str) -> dict[int, str]:
    """The loopback/any-address ports in LISTEN state in a ``/proc/net/tcp{,6}`` table.

    Each maps to the address to dial it on (an any-address listener on its family's loopback).
    """

    found: dict[int, str] = {}
    for line in table.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4 or fields[3] != "0A":
            continue
        address, _, port = fields[1].partition(":")
        try:
            if _is_loopback(address):
                found.setdefault(int(port, 16), _dial_address(address))
        except ValueError:
            continue
    return found


def listening_ports(table: str) -> set[int]:
    """The loopback/any-address ports in LISTEN state in a ``/proc/net/tcp{,6}`` table."""

    return set(listening_addresses(table))


def listener_in(pid: int, port: int) -> str | None:
    """The address to dial for loopback ``port`` in ``pid``'s network namespace, or ``None``."""

    for name in ("tcp", "tcp6"):
        try:
            table = Path(f"/proc/{pid}/net/{name}").read_text(encoding="ascii", errors="replace")
        except OSError:
            continue
        address = listening_addresses(table).get(port)
        if address is not None:
            return address
    return None


def _listens(pid: int, port: int) -> bool:
    return listener_in(pid, port) is not None


def _fenced_namespaces(root: int | None = None) -> dict[int, list[int]]:
    """CLIO's descendants (or ``root``'s) outside its own network namespace, by inode."""

    import psutil  # noqa: PLC0415

    own = _net_inode("self")
    if own is None:
        return {}
    try:
        descendants = psutil.Process(root).children(recursive=True)
    except psutil.Error:
        return {}
    found: dict[int, list[int]] = {}
    for process in descendants:
        inode = _net_inode(process.pid)
        if inode is not None and inode != own:
            found.setdefault(inode, []).append(process.pid)
    return found


def find_fenced_namespace(port: int, child_id: str = "") -> FencedNamespace | None:
    """The fenced namespace listening on loopback ``port``, or ``None``.

    With ``child_id`` (the serving child's egress channel), only that child's namespace is
    considered when its processes carry the marker. More than one candidate is ambiguous and
    returns ``None``, so a token is never sent to a namespace that may not be the server's.
    On Windows the result names the server's loopback agent (``inode`` 0).
    """

    if sys.platform == "win32":
        from clio_agent.runtime.fence_loopback import find_server  # noqa: PLC0415

        agent = find_server(port, child_id)
        return FencedNamespace(agent, 0) if agent is not None else None
    if not sys.platform.startswith("linux"):
        return None
    namespaces = _fenced_namespaces()
    if child_id:
        marked = {
            inode: pids
            for inode, pids in namespaces.items()
            if any(_carries(pid, child_id) for pid in pids)
        }
        namespaces = marked or namespaces
    listening = [
        FencedNamespace(pids[0], inode)
        for inode, pids in namespaces.items()
        if _listens(pids[0], port)
    ]
    if len(listening) > 1:
        logger.warning(
            "fenced service namespace ambiguous reason=fenced_service_ambiguous port=%s "
            "namespaces=%s",
            port,
            [target.inode for target in listening],
        )
        return None
    return listening[0] if listening else None


def terminal_listener(root_pid: int, port: int) -> FencedNamespace | None:
    """Find this terminal's listening process, never an ambient host or sibling listener."""
    if not sys.platform.startswith("linux"):
        return None
    loopbacks = {
        "tcp": {"0100007F", "00000000"},
        "tcp6": {"0" * 32, "0" * 24 + "01000000"},
    }
    for inode, pids in _fenced_namespaces(root_pid).items():
        for table, addresses in loopbacks.items():
            endpoints = {f"{address}:{port:04X}" for address in addresses}
            try:
                path = Path(f"/proc/{pids[0]}/net/{table}")
                listening = {
                    f"socket:[{row[9]}]"
                    for line in path.read_text(encoding="ascii").splitlines()[1:]
                    if len(row := line.split()) >= 10 and row[3] == "0A" and row[1] in endpoints
                }
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
            if not listening:
                continue
            for pid in pids:
                try:
                    if any(
                        os.readlink(fd) in listening for fd in Path(f"/proc/{pid}/fd").iterdir()
                    ):
                        return FencedNamespace(pid, inode, ipv6=table == "tcp6")
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    continue  # A process or descriptor retired during the ownership check.
    return None


def launch_listener(root: int, port: int) -> tuple[FencedNamespace, str] | None:
    """The network namespace of ``root``'s launch that listens on loopback ``port``.

    ``root`` is a process outside the fence that started it (CLIO's loopback agent): its
    descendants in a network namespace other than CLIO's are the launch's. Returns the
    namespace and the address to dial in it, or ``None``.
    """

    for inode, pids in _fenced_namespaces(root).items():
        address = listener_in(pids[0], port)
        if address is not None:
            return FencedNamespace(pids[0], inode), address
    return None


def connect_in_namespace(
    target: FencedNamespace, port: int, timeout: float = 10.0, address: str | None = None
) -> socket.socket:
    """Connect to ``address:port`` (a loopback address) inside ``target``; return it, blocking.

    Raises:
        OSError: The namespace is gone, could not be joined, or nothing accepted.
    """

    if sys.platform == "win32":
        from clio_agent.runtime.fence_loopback import connect  # noqa: PLC0415

        return connect(target.pid, port, timeout)
    ours, theirs = socket.socketpair()
    with ours:
        try:
            helper = subprocess.Popen(  # noqa: S603 - CLIO's own interpreter and code
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    _HELPER,
                    str(target.pid),
                    str(target.inode),
                    str(port),
                    str(theirs.fileno()),
                    str(timeout),
                    address if address is not None else ("::1" if target.ipv6 else "127.0.0.1"),
                ],
                pass_fds=(theirs.fileno(),),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        finally:
            theirs.close()
        ours.settimeout(timeout + _HELPER_EXIT_S)
        try:
            message, fds, _flags, _address = socket.recv_fds(ours, 16, 1)
        finally:
            try:
                helper.wait(timeout=_HELPER_EXIT_S)
            except subprocess.TimeoutExpired:
                helper.kill()
                helper.wait()
    if message == b"K" and fds:
        conn = socket.socket(fileno=fds[0])
        # The helper connected with a timeout, which left the shared file non-blocking.
        conn.settimeout(None)
        return conn
    for fd in fds:
        os.close(fd)
    code = int(message[1:]) if message[:1] == b"E" and message[1:].isdigit() else errno.EIO
    raise OSError(code, f"fenced service dial failed: {os.strerror(code)}")


__all__ = [
    "FENCE_CHILD_VARIABLE",
    "FencedNamespace",
    "connect_in_namespace",
    "fenced_services_possible",
    "find_fenced_namespace",
    "launch_listener",
    "listener_in",
    "listening_addresses",
    "listening_ports",
    "terminal_listener",
]
