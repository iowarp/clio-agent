"""Reach a fenced server's loopback listeners from outside Windows' native MXC fence.

Codex's MXC container lets a confined child dial out to the host's loopback, but drops
connections from the host to the container's own loopback listeners (Microsoft documents
host-to-container ingress as unresolved), and the two share one port space, so the host
cannot listen on the same port either. A fenced MCP server's sign-in page or port forward
on ``127.0.0.1:<port>`` would be unreachable from the desktop and from CLIO.

So on that fence, CLIO starts each stdio MCP server behind
:mod:`clio_agent.runtime.fence_loopback_agent`, which keeps one connection out to the
:class:`LoopbackPublisher` here. When the server writes a loopback address in its output, the
agent asks to publish that port. The publisher checks that the server's own launch listens on
it (a process in its tree, or in the AppContainer the fence started it in, which is how a
detached port forward whose launcher has exited stays attributed to it), opens a host listener
on a fresh loopback port, and the address is
rewritten to it. Each connection to that port is spliced to a connection the agent makes to
the server's listener from inside the container. The host port belongs to the server (its
name, connector and folder), not one launch: a respawn, or a new proxy superseding the old,
takes it over once it listens on it, so an address it gave out, such as a
pvserver forward a viewer holds, keeps working. The host port listens only while the
server's launch does: when its listener closes (a served port's forward ended with its
job, say) the host port stops listening, so a connection is refused as a closed port would
be, and stays reserved for a while in case the same port is bound again; then it is
released and the agent forgets it, so the next time the server names that port it is
published afresh. CLIO itself reaches a declared MCP App
service the same way without a host listener (:func:`connect`). Only ports the server's
launch listens on are ever published or dialed, and only on loopback. Linux and macOS are
unchanged.
"""

from __future__ import annotations

import ipaddress
import logging
import secrets
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from clio_agent.runtime.fence_loopback_agent import VARIABLE, splice

logger = logging.getLogger(__name__)

AGENT = Path(__file__).with_name("fence_loopback_agent.py")

_HELLO_S = 10.0
_LISTEN_WAIT_S = 2.0
#: How long a relaunched server has to listen again on a port it published before.
_ADOPT_S = 30.0
#: How long a gone server's published ports stay open with no relaunch of it started.
_RELAUNCH_WAIT_S = 120.0
#: How often the publisher checks that each published port is still listened on.
_WATCH_S = 1.0
#: How long a port whose listener closed keeps its host port, refusing connections, before
#: it is released; a forward restarted on the same port within it gets its address back.
_REBIND_WAIT_S = 45.0
_DIAL_S = 10.0
_QUERY_LIMITED = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_APP_CONTAINER_SID = 31


def publishing_applies(state: Any) -> bool:
    """Whether ``state`` is Windows' native MXC fence, whose loopback listeners need this."""

    from clio_agent.runtime.sandbox import MECHANISM_CODEX  # noqa: PLC0415 - import cycle

    details = getattr(state, "details", {}) or {}
    return bool(
        sys.platform == "win32"
        and getattr(state, "active", False)
        and getattr(state, "mechanism", "") == MECHANISM_CODEX
        and details.get("codex", {}).get("implementation") == "mxc"
    )


@dataclass
class _Server:
    """One running agent: its control connection, and the ports published for its server."""

    token: str
    pid: int
    control: socket.socket
    child_id: str = ""
    #: The AppContainer SID of the server's launch ("" when it has none).
    container: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock)
    started: float = field(default_factory=time.monotonic)

    def send(self, line: str) -> None:
        with self.lock:
            self.control.sendall(line.encode("ascii") + b"\n")


@dataclass
class _Published:
    """One published port of a server's spawn plan, kept across relaunches of the server.

    ``server`` is the running agent it is dialed through, or ``None`` while the server is
    gone (its process died and the same spawn plan, holding the same token, starts it again).
    """

    token: str
    port: int
    listeners: list[socket.socket]
    address: str
    server: _Server | None
    #: When the server went (``time.monotonic``), while it is gone.
    gone: float | None = None
    #: Whether ``listeners`` listen. When the server's launch stops listening on ``port``
    #: they are bound only, which refuses connections and keeps the host ports reserved.
    listening: bool = True
    #: When they stopped listening (``time.monotonic``), while they do not.
    parked: float | None = None

    @property
    def host_port(self) -> tuple[int, bool]:
        return self.listeners[0].getsockname()[1], len(self.listeners) > 1


def _is_loopback(ip: str) -> bool:
    try:
        address = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def _tree(pid: int) -> set[int]:
    import psutil  # noqa: PLC0415

    try:
        return {pid, *(child.pid for child in psutil.Process(pid).children(recursive=True))}
    except psutil.Error:
        return set()


def _container_sid(pid: int) -> str:
    """The AppContainer SID on ``pid``'s token, or ``""`` (not one, gone, or not Windows).

    The MXC fence runs each launch in an AppContainer of its own, and Windows stamps that SID
    on every process started inside it, whatever becomes of its parent.
    """

    if sys.platform != "win32" or pid <= 0:
        return ""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    process = kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
    if not process:
        return ""
    token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
            return ""
        try:
            buffer = ctypes.create_string_buffer(256)
            size = wintypes.DWORD()
            if not advapi32.GetTokenInformation(
                token, _TOKEN_APP_CONTAINER_SID, buffer, len(buffer), ctypes.byref(size)
            ):
                return ""
            sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            text = wintypes.LPWSTR()
            if not sid or not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
                return ""
            try:
                return text.value or ""
            finally:
                kernel32.LocalFree(text)
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(process)


def _connections() -> list[Any] | None:
    """This host's TCP sockets, or ``None`` when they cannot be read."""

    import psutil  # noqa: PLC0415

    try:
        return list(psutil.net_connections(kind="tcp"))
    except (psutil.Error, OSError) as exc:
        logger.warning("fence loopback listeners unreadable reason=net_table_error error=%r", exc)
        return None


def _close_listener(listener: socket.socket) -> None:
    """Close ``listener`` so that a thread blocked accepting on it returns.

    Closing alone wakes such a thread on Windows; on Linux only a shutdown does.
    """

    try:
        listener.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # Not listening, or the platform refuses a shutdown of a listener.
    listener.close()


def _listener_address(
    pid: int,
    port: int,
    container: str = "",
    table: list[Any] | None = None,
    *,
    quiet: bool = False,
) -> str | None:
    """The address to dial for loopback ``port`` when ``pid``'s launch listens on it.

    The launch is ``pid``'s process tree, and, given its ``container`` SID, every process in
    that AppContainer: a listener started by a launcher that has since exited (a detached port
    forward) is no longer in the tree but stays in the container. ``table`` is a read of
    :func:`_connections` to reuse; without one it is read here. ``quiet`` drops the per-call
    log of a listener found through the container, for the publisher's once-a-second watch.
    """

    import psutil  # noqa: PLC0415

    if table is None:
        table = _connections()
        if table is None:
            return None
    tree = _tree(pid)
    for conn in table:
        if conn.status != psutil.CONN_LISTEN or not conn.laddr or conn.laddr.port != port:
            continue
        if not _is_loopback(conn.laddr.ip):
            continue
        if conn.pid in tree or (container and conn.pid and _container_sid(conn.pid) == container):
            if conn.pid not in tree and not quiet:
                logger.info(
                    "fence loopback listener outside tree via=container port=%s pid=%s agent=%s",
                    port,
                    conn.pid,
                    pid,
                )
            ip = conn.laddr.ip
            if ipaddress.ip_address(ip.split("%", 1)[0]).is_unspecified:
                return "::1" if ":" in ip else "127.0.0.1"
            return ip
    return None


class LoopbackPublisher:
    """CLIO's end of every agent's control connection (one per CLIO process)."""

    def __init__(self) -> None:
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        self._lock = threading.Lock()
        #: Told when a server starts or goes, or a published port changes hands.
        self._changed = threading.Condition(self._lock)
        self._tokens: dict[str, str] = {}
        self._lineages: dict[str, str] = {}
        self._servers: dict[str, _Server] = {}
        self._published: dict[tuple[str, int], _Published] = {}
        self._dials: dict[str, tuple[str, threading.Event, list[socket.socket]]] = {}
        threading.Thread(target=self._accept, name="fence-loopback", daemon=True).start()
        threading.Thread(target=self._watch, name="fence-loopback-watch", daemon=True).start()

    def register(self, lineage: str = "") -> str:
        """The token every launch of the server ``lineage`` names shares (``""``: a new one)."""

        with self._lock:
            token = self._lineages.get(lineage, "") if lineage else ""
            if not token:
                token = secrets.token_hex(16)
                if lineage:
                    self._lineages[lineage] = token
            self._tokens.setdefault(token, "")
        return token

    def label(self, token: str, child_id: str) -> None:
        """Record the egress channel of the server ``token`` was issued to."""

        with self._lock:
            if token in self._tokens:
                self._tokens[token] = child_id

    def _accept(self) -> None:
        while True:
            try:
                conn, _peer = self._listener.accept()
            except OSError as exc:
                logger.warning("fence loopback publisher stopped reason=accept_error error=%r", exc)
                return
            threading.Thread(target=self._greet, args=(conn,), daemon=True).start()

    def _greet(self, conn: socket.socket) -> None:
        conn.settimeout(_HELLO_S)
        try:
            first = _read_line(conn)
        except OSError:
            conn.close()
            return
        parts = first.split()
        if len(parts) == 3 and parts[0] == "DATA":
            self._attach(conn, parts[1], parts[2])
        elif len(parts) == 3 and parts[0] == "HELLO" and parts[2].isdigit():
            self._serve(conn, parts[1], int(parts[2]))
        else:
            conn.close()

    def _serve(self, conn: socket.socket, token: str, pid: int) -> None:
        import psutil  # noqa: PLC0415

        with self._lock:
            child_id = self._tokens.get(token)
        try:
            ours = pid in {child.pid for child in psutil.Process().children(recursive=True)}
        except psutil.Error:
            ours = False
        if child_id is None or not ours:
            logger.warning("fence loopback agent refused reason=unknown_agent pid=%s", pid)
            conn.close()
            return
        conn.settimeout(None)
        server = _Server(
            token=token, pid=pid, control=conn, child_id=child_id, container=_container_sid(pid)
        )
        key = secrets.token_hex(8)
        with self._lock:
            self._servers[key] = server
            self._changed.notify_all()
        try:
            with conn.makefile("rb") as lines:
                for raw in lines:
                    self._command(server, raw.decode("ascii", "replace").split())
        except OSError as exc:
            logger.debug("fence loopback agent gone reason=control_closed error=%r", exc)
        finally:
            # Its published ports stay open for a relaunch of the same server (the same
            # token), which takes them over; connections wait for it (:meth:`_target`).
            with self._lock:
                self._servers.pop(key, None)
                for entry in self._published.values():
                    if entry.server is server:
                        entry.server = None
                        entry.gone = time.monotonic()
                self._changed.notify_all()
            conn.close()

    def _command(self, server: _Server, parts: list[str]) -> None:
        if len(parts) == 2 and parts[0] == "PUB" and parts[1].isdigit():
            port = int(parts[1])
            published = self._publish(server, port)
            if published is None:
                server.send(f"NONE {port}")
            else:
                server.send(f"MAP {port} {published[0]} {int(published[1])}")
        elif len(parts) == 2 and parts[0] == "FAIL":
            self._finish(parts[1], None)

    def _publish(self, server: _Server, port: int) -> tuple[int, bool] | None:
        """``(host port, same port on [::1])`` for the server's ``port``, or ``None``."""

        with self._lock:
            entry = self._published.get((server.token, port))
        if entry is not None and entry.server is server and entry.listening:
            return entry.host_port
        if entry is None and self._owns(port):
            # Another server's published address (e.g. a pvserver handed to a client).
            return None
        deadline = time.monotonic() + _LISTEN_WAIT_S
        container = self._container(server)
        address = _listener_address(server.pid, port, container)
        while address is None and time.monotonic() < deadline:
            time.sleep(0.2)
            address = _listener_address(server.pid, port, container)
        if address is None:
            logger.info("fence loopback not published reason=not_listening port=%s", port)
            return None
        if entry is not None and self._reopen(entry, server, address):
            return entry.host_port
        listeners = [socket.create_server(("127.0.0.1", 0))]
        try:
            listeners.append(socket.create_server(("::1", port), family=socket.AF_INET6))
        except OSError as exc:
            # The server holds [::1] or the IPv6 wildcard itself; its URLs take the host port.
            logger.info("fence loopback same port unavailable port=%s error=%r", port, exc)
        entry = _Published(
            token=server.token, port=port, listeners=listeners, address=address, server=server
        )
        with self._lock:
            self._published[(server.token, port)] = entry
        for listener in listeners:
            threading.Thread(target=self._relay, args=(entry, listener), daemon=True).start()
        outer, same = entry.host_port
        logger.info(
            "fence loopback published port=%s host_port=%s same_port_v6=%s pid=%s",
            port,
            outer,
            same,
            server.pid,
        )
        return outer, same

    def _adopt(self, entry: _Published, server: _Server, address: str) -> None:
        """Hand ``entry``'s host listeners to ``server``, a relaunch of the server it was for."""

        with self._lock:
            entry.server = server
            entry.address = address
            entry.gone = None
            self._changed.notify_all()
        logger.info(
            "fence loopback kept port=%s host_port=%s pid=%s",
            entry.port,
            entry.host_port[0],
            server.pid,
        )

    def _watch(self) -> None:
        """Keep each published port listening exactly while its server's launch listens on it."""

        while True:
            time.sleep(_WATCH_S)
            with self._lock:
                entries = list(self._published.values())
                servers = list(self._servers.values())
            if not entries:
                continue
            table = _connections()
            if table is None:
                continue
            for entry in entries:
                try:
                    self._check(entry, servers, table)
                except Exception:  # noqa: BLE001 - one entry must not stop the watch
                    logger.exception("fence loopback watch failed port=%s", entry.port)

    def _check(self, entry: _Published, servers: list[_Server], table: list[Any]) -> None:
        """Bring ``entry`` in line with what its server's launches (any of them) listen on."""

        running = entry.server
        others = [s for s in servers if s.token == entry.token and s is not running]
        candidates = ([running] if running is not None else []) + others
        for server in candidates:
            container = self._container(server, quiet=True)
            address = _listener_address(server.pid, entry.port, container, table, quiet=True)
            if address is not None:
                if not entry.listening or entry.server is not server:
                    self._reopen(entry, server, address)
                return
        now = time.monotonic()
        if not entry.listening:
            parked = entry.parked
            if parked is not None and now - parked > _REBIND_WAIT_S:
                self._release(entry, "not_listening")
            return
        if running is not None:
            self._park(entry)  # its launch no longer listens: the forward ended, say
        elif candidates:
            # A relaunch that has not listened on the port since it started has dropped it.
            if all(now - s.started > _ADOPT_S for s in candidates):
                self._park(entry)
        elif entry.gone is not None and now - entry.gone > _RELAUNCH_WAIT_S:
            # No relaunch of the server started (its connector was turned off, say).
            self._release(entry, "no_relaunch")

    def _park(self, entry: _Published) -> None:
        """Stop ``entry``'s host listeners listening, keeping their ports bound.

        A connection to them is then refused as a closed port's would be, and the address
        given out comes back if the server's launch listens on the port again within
        :data:`_REBIND_WAIT_S`. A port that cannot be held is released instead.
        """

        with self._lock:
            if not entry.listening or self._published.get((entry.token, entry.port)) is not entry:
                return
            bound = [(listener.family, listener.getsockname()) for listener in entry.listeners]
            for listener in entry.listeners:
                _close_listener(listener)
            held: list[socket.socket] = []
            failure: OSError | None = None
            for family, address in bound:
                placeholder = socket.socket(family, socket.SOCK_STREAM)
                try:
                    if sys.platform != "win32":
                        # As socket.create_server does: a closed connection's TIME_WAIT on
                        # the port must not stop it being bound again.
                        placeholder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    placeholder.bind(address)
                except OSError as exc:
                    placeholder.close()
                    failure = exc
                    break
                held.append(placeholder)
            entry.listeners = held
            entry.listening = False
            entry.parked = time.monotonic()
            self._changed.notify_all()
        if failure is not None:
            logger.info("fence loopback not kept port=%s error=%r", entry.port, failure)
            self._release(entry, "not_listening")
            return
        logger.info(
            "fence loopback stopped listening reason=not_listening port=%s host_port=%s",
            entry.port,
            entry.host_port[0],
        )

    def _reopen(self, entry: _Published, server: _Server, address: str) -> bool:
        """Hand ``entry`` to ``server``, making its host ports listen again if they do not.

        Returns whether ``entry`` is published, else it has been (or already was) released.
        """

        with self._lock:
            if self._published.get((entry.token, entry.port)) is not entry:
                return False
            reopened = not entry.listening
            failure: OSError | None = None
            if reopened:
                try:
                    for listener in entry.listeners:
                        listener.listen()
                except OSError as exc:
                    failure = exc
                else:
                    entry.listening = True
                    entry.parked = None
        if failure is not None:
            logger.info("fence loopback not reopened port=%s error=%r", entry.port, failure)
            self._release(entry, "listen_error")
            return False
        self._adopt(entry, server, address)
        if reopened:
            for listener in entry.listeners:
                threading.Thread(target=self._relay, args=(entry, listener), daemon=True).start()
        return True

    def _release(self, entry: _Published, reason: str) -> None:
        """Close ``entry``'s host ports for good, and tell its server's agent to forget them.

        The agent then asks to publish the port again the next time the server names it,
        so a later listener on the same port gets an address of its own.
        """

        with self._lock:
            if self._published.get((entry.token, entry.port)) is not entry:
                return
            self._published.pop((entry.token, entry.port))
            host_port = entry.listeners[0].getsockname()[1] if entry.listeners else 0
            listeners, entry.listeners = entry.listeners, []
            entry.listening = False
            server = entry.server
            self._changed.notify_all()
        for listener in listeners:
            _close_listener(listener)
        if server is not None and host_port:
            try:
                server.send(f"DROP {entry.port} {host_port}")
            except OSError as exc:
                logger.debug("fence loopback drop unsent port=%s error=%r", entry.port, exc)
        logger.info(
            "fence loopback closed reason=%s port=%s host_port=%s", reason, entry.port, host_port
        )

    def _owns(self, port: int) -> bool:
        """Whether ``port`` is one of this publisher's own host listeners."""

        if port == self.port:
            return True
        with self._lock:
            entries = list(self._published.values())
        for entry in entries:
            for listener in entry.listeners:
                if listener.fileno() != -1 and listener.getsockname()[1] == port:
                    return True
        return False

    def _relay(self, entry: _Published, listener: socket.socket) -> None:
        while True:
            try:
                conn, _peer = listener.accept()
            except OSError:
                return
            threading.Thread(target=self._bridge, args=(entry, conn), daemon=True).start()

    def _bridge(self, entry: _Published, conn: socket.socket) -> None:
        target = self._target(entry)
        if target is None:
            conn.close()
            return
        server, address = target
        try:
            inner = self.dial(server, address, entry.port, _DIAL_S)
        except OSError as exc:
            logger.warning(
                "fence loopback dial failed reason=dial_error port=%s error=%r", entry.port, exc
            )
            conn.close()
            return
        splice(conn, inner)

    def _target(self, entry: _Published) -> tuple[_Server, str] | None:
        """The running server and address to dial for ``entry``, or ``None`` to refuse.

        While the server is gone the connection waits for its relaunch, which the person
        sees and can stop. A relaunch that has not listened on the port :data:`_ADOPT_S`
        after it started has dropped it (the forward ended with its job, say): refused, as a
        closed port. With no relaunch :data:`_RELAUNCH_WAIT_S` after the server went (its
        connector was turned off, say), the port is closed and the connection refused.
        """

        while True:
            with self._lock:
                if entry.server is not None:
                    return entry.server, entry.address
                relaunched = [s for s in self._servers.values() if s.token == entry.token]
                gone = entry.gone
            if not relaunched and gone is not None and time.monotonic() - gone > _RELAUNCH_WAIT_S:
                self._release(entry, "no_relaunch")
                return None
            for server in relaunched:
                address = _listener_address(server.pid, entry.port, self._container(server))
                if address is not None:
                    self._adopt(entry, server, address)
                    return server, address
            now = time.monotonic()
            if relaunched and all(now - s.started > _ADOPT_S for s in relaunched):
                logger.info(
                    "fence loopback refused reason=not_listening_after_relaunch port=%s",
                    entry.port,
                )
                return None
            with self._lock:
                self._changed.wait(0.5)

    def dial(self, server: _Server, address: str, port: int, timeout: float) -> socket.socket:
        """A connection to ``address:port`` made by ``server``'s agent inside the container.

        Raises:
            OSError: The agent could not connect, or did not answer in time.
        """

        ident = secrets.token_hex(8)
        ready = threading.Event()
        slot: list[socket.socket] = []
        with self._lock:
            self._dials[ident] = (server.token, ready, slot)
        try:
            server.send(f"DIAL {ident} {address} {port}")
            if not ready.wait(timeout) or not slot:
                raise OSError(f"the fenced server did not connect to port {port}")
        finally:
            with self._lock:
                self._dials.pop(ident, None)
        sock = slot[0]
        sock.settimeout(None)
        return sock

    def _attach(self, conn: socket.socket, token: str, ident: str) -> None:
        with self._lock:
            waiting = self._dials.get(ident)
        if waiting is None or waiting[0] != token:
            conn.close()
            return
        self._finish(ident, conn)

    def _finish(self, ident: str, conn: socket.socket | None) -> None:
        with self._lock:
            waiting = self._dials.get(ident)
        if waiting is None:
            if conn is not None:
                conn.close()
            return
        if conn is not None:
            waiting[2].append(conn)
        waiting[1].set()

    def find(self, port: int, child_id: str = "") -> tuple[_Server, str] | None:
        """The running server (preferring ``child_id``'s) whose tree listens on ``port``."""

        with self._lock:
            servers = list(self._servers.values())
        marked = [server for server in servers if child_id and server.child_id == child_id]
        for server in marked or servers:
            address = _listener_address(server.pid, port, self._container(server))
            if address is not None:
                return server, address
        return None

    def _container(self, server: _Server, *, quiet: bool = False) -> str:
        """``server``'s container SID, when no other running server shares it (else ``""``).

        A shared SID would no longer single out one server's launch, so its listeners are then
        found through its process tree only. ``quiet`` drops the warning, for the watch.
        """

        if not server.container:
            return ""
        with self._lock:
            others = [other for other in self._servers.values() if other is not server]
        if any(other.container == server.container for other in others):
            if quiet:
                return ""
            logger.warning(
                "fence loopback container shared reason=ambiguous_container pid=%s", server.pid
            )
            return ""
        return server.container


_PUBLISHER: LoopbackPublisher | None = None
_PUBLISHER_LOCK = threading.Lock()


def publisher() -> LoopbackPublisher:
    """This process's publisher, started on first use."""

    global _PUBLISHER
    with _PUBLISHER_LOCK:
        if _PUBLISHER is None:
            _PUBLISHER = LoopbackPublisher()
        return _PUBLISHER


def wrap_publishing(
    command: str, args: list[str], state: Any, lineage: str = ""
) -> tuple[str, list[str], dict[str, str], str]:
    """``(command, args, env, token)``: ``command`` behind the agent on the MXC fence.

    Elsewhere the argv is unchanged, with no env and an empty token. ``lineage``: register.
    """

    if not publishing_applies(state):
        return command, list(args), {}, ""
    try:
        owner = publisher()
    except OSError as exc:
        logger.warning("fence loopback publishing unavailable reason=listen_error error=%r", exc)
        return command, list(args), {}, ""
    token = owner.register(lineage)
    argv = ["-I", "-S", str(AGENT), "--", command, *args]
    return sys.executable, argv, {VARIABLE: f"{owner.port}:{token}"}, token


def publishing_active() -> bool:
    """Whether any fenced server here is behind the agent (so its listeners need it)."""

    return _PUBLISHER is not None


def find_server(port: int, child_id: str = "") -> int | None:
    """The agent pid of the fenced server listening on loopback ``port``, or ``None``."""

    if _PUBLISHER is None:
        return None
    found = _PUBLISHER.find(port, child_id)
    return found[0].pid if found else None


def connect(pid: int, port: int, timeout: float) -> socket.socket:
    """A connection to the fenced server ``pid``'s listener on loopback ``port``.

    Raises:
        OSError: No such server listens on ``port``, or its agent could not connect.
    """

    found = _PUBLISHER.find(port) if _PUBLISHER is not None else None
    if found is None or found[0].pid != pid:
        raise OSError(f"no fenced server listens on port {port}")
    server, address = found
    return _PUBLISHER.dial(server, address, port, timeout)


def _read_line(conn: socket.socket) -> str:
    data = b""
    while not data.endswith(b"\n") and len(data) < 256:
        chunk = conn.recv(1)
        if not chunk:
            break
        data += chunk
    return data.decode("ascii", "replace")


__all__ = [
    "AGENT",
    "LoopbackPublisher",
    "connect",
    "find_server",
    "publisher",
    "publishing_active",
    "publishing_applies",
    "wrap_publishing",
]
