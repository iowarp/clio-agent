"""Reach a fenced server's loopback listeners from outside the fence (Windows MXC, Linux).

Codex's MXC container drops host connections to its own loopback listeners (Microsoft
documents host-to-container ingress as unresolved) and shares the host's port space; Linux's
fence gives each launch a network namespace of its own, whose loopback the host cannot reach.
A fenced MCP server's sign-in page or port forward on ``127.0.0.1:<port>`` would be
unreachable from the desktop and from CLIO.

So CLIO starts each stdio MCP server behind :mod:`clio_agent.runtime.fence_loopback_agent`,
which keeps one connection out to the :class:`LoopbackPublisher` here. When the server writes
a loopback address in its output, the agent asks to publish that port. The publisher checks
that the server listens on it: a process in its launch's tree or AppContainer (so a detached
forward whose launcher exited stays attributed to it), or on Linux the network namespace the
fence started under the agent; else a fence another launch of the same server has had, such
as a host-wide forward that launch started (:mod:`clio_agent.runtime.fence_ownership`). It
opens a host listener on loopback (on Linux the same port when the host has it free), and the
address, bare or in a URL, is rewritten to that ``127.0.0.1`` socket: exactly what CLIO
bound, never ``localhost:<port>``, whose ``127.0.0.1`` half is the server's unreachable
in-fence listener or another program's. Each connection is spliced to one made to the
listener inside its
fence: on Windows by the agent of a launch in that container; on Linux, where the agent runs
outside around the fenced argv, by a helper joining the namespace
(:mod:`clio_agent.runtime.fence_service`). The spliced pair's bytes are copied by the byte
pump (:mod:`clio_agent.runtime.net_pump`), a process of its own, so a busy CLIO server never
stalls a forward.

The host port belongs to the server's lineage (its name, connector and folder), not one
launch: a respawn, or a new proxy superseding the old, takes it over once it listens on it,
so an address it gave out (a pvserver forward a viewer holds) keeps working. It outlives the
CLIO process too: the host port of each server's port is recorded
(:mod:`clio_agent.runtime.fence_loopback_ports`), and when CLIO starts again and a launch of
the server is back, a port it still listens on (a detached forward) is published on the same
host port, so connector values, saved views and the conversation keep their address. On Windows,
whose container shares the host's port space, a listener is one host-wide socket whichever
lineage of a server names it (a host-wide server such as a plugin is launched per folder,
and per navigation page): another lineage of the same server that shows it listens on the
port gets the same host port, and a launch of a different server is refused it. It listens only
while the listener does: when it closes, connections are refused as by a closed port and the
port stays reserved in case it is bound again; then it is released and every launch it was
given to forgets it.
Every request to publish is answered, never left to a clock; a failure is answered with the
error and a CLIO page saying why (:mod:`clio_agent.runtime.fence_loopback_notice`).
CLIO reaches a declared MCP App service the same way without a host listener
(:func:`connect`). Only ports the server listens on are published or dialed, only on
loopback. macOS's fence shares the host's loopback, so it is unchanged.
"""

from __future__ import annotations

import logging
import secrets
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from clio_agent.runtime.fence_appcontainer import container_sid as _container_sid
from clio_agent.runtime.fence_loopback_agent import VARIABLE
from clio_agent.runtime.fence_loopback_notice import NoticePages, reason_text, refuse
from clio_agent.runtime.fence_loopback_ports import HostPorts
from clio_agent.runtime.fence_ownership import Fences, connections, dial_launch, own_listener
from clio_agent.runtime.net_pump import KIND_SPLICE, REASON_PUMP_STOPPED, pump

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
#: Linux's fence gives each launch a network namespace: the agent runs outside, around it.
_LINUX = sys.platform.startswith("linux")
AGENT_OUTSIDE = _LINUX


def publishing_applies(state: Any) -> bool:
    """Whether ``state`` is a fence whose loopback listeners the host cannot reach.

    That is Windows' native MXC fence and a container of CLIO's there, and the Linux fence that proved each launch has a
    network namespace of its own (``net_enforcement`` ``proxy``). macOS shares the host's.
    """

    from clio_agent.runtime.sandbox import MECHANISM_CODEX, NET_ENFORCEMENT_PROXY  # noqa: PLC0415
    from clio_agent.runtime.windows_containers import Containers  # noqa: PLC0415 - import cycle

    details = getattr(state, "details", {}) or {}
    if not (getattr(state, "active", False) and getattr(state, "mechanism", "") == MECHANISM_CODEX):
        return False
    if sys.platform == "win32":
        return (
            details.get("codex", {}).get("implementation") == "mxc"
            or details.get("container") == Containers.usable
        )
    return _LINUX and details.get("net_enforcement") == NET_ENFORCEMENT_PROXY


@dataclass
class _Server:
    """One running agent: its control connection, and the ports published for its server."""

    token: str
    pid: int
    control: socket.socket
    child_id: str = ""
    #: The AppContainer SID of the server's launch ("" when it has none).
    container: str = ""
    #: The server it is a launch of (:func:`~clio_agent.runtime.fence_ownership.server_identity`).
    identity: str = ""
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
    #: The fence of another launch of the same server that the listener is in ("": the
    #: running server's own launch).
    fence: str = ""
    #: The tokens of the server's other lineages (another folder's launch of a host-wide
    #: server) that were handed this port on a port space shared with the host.
    holders: set[str] = field(default_factory=set[str])

    def held_by(self, server: _Server) -> bool:
        """Whether ``server`` is a launch the port was published or handed to."""

        return server.token == self.token or server.token in self.holders

    @property
    def host_port(self) -> tuple[int, bool]:
        return self.listeners[0].getsockname()[1], len(self.listeners) > 1


def _close_listener(listener: socket.socket) -> None:
    """Close ``listener`` so that a thread blocked accepting on it returns.

    Closing alone wakes such a thread on Windows; on Linux only a shutdown does.
    """

    try:
        listener.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # Not listening, or the platform refuses a shutdown of a listener.
    listener.close()


def _host_listener(port: int, before: int = 0) -> socket.socket:
    """A host listener on ``127.0.0.1`` for a server's loopback ``port``.

    On Linux the server's port space is its own namespace's, so the host takes the same port
    when it is free there and the address the server gives out works unchanged. Else the
    host port ``port`` was published on ``before`` (by an earlier CLIO process: addresses
    it gave out are still held), when it is free; else (and on Windows, whose container
    shares the host's port space) a fresh port, rewritten in.
    """

    if _LINUX:
        try:
            return socket.create_server(("127.0.0.1", port))
        except OSError as exc:
            logger.info(
                "fence loopback same port taken reason=host_port_taken port=%s %r", port, exc
            )
    if before and before != port:
        try:
            return socket.create_server(("127.0.0.1", before))
        except OSError as exc:
            logger.info(
                "fence loopback earlier host port taken reason=host_port_taken port=%s "
                "host_port=%s %r",
                port,
                before,
                exc,
            )
    return socket.create_server(("127.0.0.1", 0))


class LoopbackPublisher:
    """CLIO's end of every agent's control connection (one per CLIO process)."""

    def __init__(self, ports_file: Path | None = None) -> None:
        """``ports_file``: where the host ports given out are kept across CLIO processes
        (:mod:`~clio_agent.runtime.fence_loopback_ports`; ``None``: this process only).
        """

        #: The host port each server's port was last published on, by any CLIO process.
        self.host_ports = HostPorts(ports_file)
        #: One publication of a server's port at a time (the agent's ask, or a restore).
        self._publishing: dict[tuple[str, int], threading.Lock] = {}
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        self._lock = threading.Lock()
        #: Told when a server starts or goes, or a published port changes hands.
        self._changed = threading.Condition(self._lock)
        self._tokens: dict[str, str] = {}
        self._lineages: dict[str, str] = {}
        self._identities: dict[str, str] = {}
        self._servers: dict[str, _Server] = {}
        self._published: dict[tuple[str, int], _Published] = {}
        self._dials: dict[str, tuple[str, threading.Event, list[socket.socket]]] = {}
        #: The fences each server's launches have had, to find its listeners in them.
        self.fences = Fences()
        self.notices = NoticePages()
        threading.Thread(target=self._accept, name="fence-loopback", daemon=True).start()
        threading.Thread(target=self._watch, name="fence-loopback-watch", daemon=True).start()

    def register(self, lineage: str = "", identity: str = "") -> str:
        """The token every launch of the server ``lineage`` names shares (``""``: a new one).

        ``identity`` is the server it is a launch of, whose launches' fences its listeners
        may be in (``""``: the lineage alone).
        """

        with self._lock:
            token = self._lineages.get(lineage, "") if lineage else ""
            if not token:
                token = secrets.token_hex(16)
                if lineage:
                    self._lineages[lineage] = token
            self._tokens.setdefault(token, "")
            self._identities[token] = identity or lineage or token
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
            try:
                self._serve(conn, parts[1], int(parts[2]))
            except Exception as exc:  # noqa: BLE001 - forwards: the agent's REFUSED answer
                logger.warning("fence loopback agent dropped reason=serve_error", exc_info=exc)
                refuse(conn, reason_text(exc))
            conn.close()  # so the agent never waits on a connection nobody serves
        else:
            conn.close()

    def _serve(self, conn: socket.socket, token: str, pid: int) -> None:
        import psutil  # noqa: PLC0415

        with self._lock:
            child_id = self._tokens.get(token)
            identity = self._identities.get(token, token)
        try:
            ours = pid in {child.pid for child in psutil.Process().children(recursive=True)}
        except psutil.Error:
            ours = False
        if child_id is None or not ours:
            logger.warning("fence loopback agent refused reason=unknown_agent pid=%s", pid)
            mine = child_id is not None
            refuse(
                conn, f"process {pid} is not one CLIO started" if mine else "unknown launch token"
            )
            return
        conn.settimeout(None)
        container = _container_sid(pid)
        server = _Server(token, pid, conn, child_id, container, identity)
        self.fences.note_launch(identity, pid, container)
        key = secrets.token_hex(8)
        with self._lock:
            self._servers[key] = server
            self._changed.notify_all()
        if self.host_ports.ports(identity):
            threading.Thread(
                target=self._restore, args=(server,), name="fence-loopback-restore", daemon=True
            ).start()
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
            try:
                published = self._publish(server, port)
            except Exception as exc:  # noqa: BLE001 - forwards: the agent's ERR answer
                server.send(self.notices.failed(server.token, server.identity, port, exc))
                return
            self.notices.withdraw(server.token, port)
            if published is None:
                server.send(f"NONE {port}")
            else:
                server.send(f"MAP {port} {published[0]} {int(published[1])}")
        elif len(parts) == 2 and parts[0] == "FAIL":
            self._finish(parts[1], None)

    def _publish(self, server: _Server, port: int) -> tuple[int, bool] | None:
        """``(host port, same port on [::1])`` for the server's ``port``, or ``None``."""

        with self._lock:
            gate = self._publishing.setdefault((server.token, port), threading.Lock())
        with gate:
            return self._publish_one(server, port)

    def _publish_one(self, server: _Server, port: int) -> tuple[int, bool] | None:
        with self._lock:
            entry = self._published.get((server.token, port))
        if entry is not None and entry.server is server and entry.listening:
            return entry.host_port
        shared = self._shared(server, port) if entry is None and not _LINUX else None
        if entry is None and shared is None and not _LINUX and self._owns(port):
            # Another server's published address (e.g. a pvserver handed to a client). On
            # Linux the server's ports are its own namespace's, never the host's.
            return None
        found = self._await_listener(server, port)
        if found is None:
            logger.info("fence loopback not published reason=not_listening port=%s", port)
            return None
        address, fence = found
        if shared is not None and self._hand(shared, server, address, fence):
            return shared.host_port
        if entry is not None and self._reopen(entry, server, address, fence):
            return entry.host_port
        listeners = [_host_listener(port, self.host_ports.get(server.identity, port))]
        try:
            # Not given out (the agent advertises the 127.0.0.1 one): it catches a
            # localhost:<port> the agent never sees, such as a page's own redirect.
            listeners.append(socket.create_server(("::1", port), family=socket.AF_INET6))
        except OSError as exc:
            # The server (or another program) holds [::1] or the IPv6 wildcard itself.
            logger.info("fence loopback same port unavailable port=%s error=%r", port, exc)
        entry = _Published(server.token, port, listeners, address, server, fence=fence)
        with self._lock:
            self._published[(server.token, port)] = entry
        for listener in listeners:
            threading.Thread(target=self._relay, args=(entry, listener), daemon=True).start()
        outer, same = entry.host_port
        self.host_ports.put(server.identity, port, outer)
        logger.info(
            "fence loopback published port=%s host_port=%s same_port_v6=%s pid=%s",
            port,
            outer,
            same,
            server.pid,
        )
        return outer, same

    def _restore(self, server: _Server) -> None:
        """Publish again, on the same host ports, what an earlier CLIO process published for
        ``server``'s server and is still listened on (a detached forward outlives CLIO).

        The addresses it gave out are held in connector values, saved views and the
        conversation, so each port is published as soon as a launch of the server is here to
        dial it, not when the server next names it; the agent is told unasked. A port no
        launch of it listens on within :data:`_RELAUNCH_WAIT_S` has ended: its record goes.
        """

        recorded = self.host_ports.ports(server.identity)
        waiting = set(recorded)
        deadline = time.monotonic() + _RELAUNCH_WAIT_S
        while waiting:
            with self._lock:
                if not any(s is server for s in self._servers.values()):
                    return  # gone: the next launch of the server restores them
                waiting -= {
                    entry.port
                    for entry in self._published.values()
                    if entry.listeners and self._identities.get(entry.token) == server.identity
                }
            if not waiting:
                return
            table = None if _LINUX else connections()
            for port in sorted(waiting):
                if table is None and not _LINUX:
                    break
                if self._locate(server, port, table, quiet=True) is None:
                    continue
                waiting.discard(port)
                try:
                    published = self._publish(server, port)
                except Exception:  # noqa: BLE001 - the agent asks again when it names it
                    logger.warning("fence loopback not restored port=%s", port, exc_info=True)
                    continue
                if published is None:
                    continue
                server.send(f"MAP {port} {published[0]} {int(published[1])}")
                logger.info(
                    "fence loopback restored port=%s host_port=%s was=%s pid=%s",
                    port,
                    published[0],
                    recorded[port],
                    server.pid,
                )
            if time.monotonic() >= deadline:
                break
            time.sleep(_WATCH_S)
        for port in waiting:
            self.host_ports.drop(server.identity, port, recorded[port])
            logger.info(
                "fence loopback record dropped reason=not_listening port=%s host_port=%s",
                port,
                recorded[port],
            )

    def _await_listener(self, server: _Server, port: int) -> tuple[str, str] | None:
        """:meth:`_locate` ``server``'s listener on ``port``, giving it time to start listening."""

        deadline = time.monotonic() + _LISTEN_WAIT_S
        while True:
            # An unreadable table raises: whether it listens is unknown, not "it does not".
            found = self._locate(server, port, None if _LINUX else connections(strict=True))
            if found is not None or time.monotonic() >= deadline:
                return found
            time.sleep(0.2)

    def _shared(self, server: _Server, port: int) -> _Published | None:
        """Another lineage of ``server``'s server's publication of ``port``, if there is one.

        Windows' container shares the host's port space, so a host-wide listener one
        launch started (relay's ask pages, its port forwards) is the same listener every
        launch of the server names, whatever folder it was launched for. Its host port is
        the server's, not one lineage's: each launch that names it gets the same address.
        """

        with self._lock:
            for entry in self._published.values():
                if (
                    entry.port == port
                    and entry.token != server.token
                    and entry.listeners
                    and self._identities.get(entry.token) == server.identity
                ):
                    return entry
        return None

    def _hand(self, entry: _Published, server: _Server, address: str, fence: str) -> bool:
        """Give ``server``, another lineage of ``entry``'s server, ``entry``'s host port.

        ``server`` has shown that it listens on the port (:meth:`_locate`), in its launch
        or in a fence of its server's. Returns whether ``entry`` is still published.
        """

        with self._lock:
            live = self._published.get((entry.token, entry.port)) is entry
            running = live and entry.listening and entry.server is not None
            if live:
                entry.holders.add(server.token)
        if not live:
            return False
        if not running and not self._reopen(entry, server, address, fence):
            return False
        logger.info(
            "fence loopback shared via=server_identity port=%s host_port=%s pid=%s",
            entry.port,
            entry.host_port[0],
            server.pid,
        )
        return True

    def _locate(
        self, server: _Server, port: int, table: list[Any] | None = None, *, quiet: bool = False
    ) -> tuple[str, str] | None:
        """``(address, fence)`` of ``server``'s listener on loopback ``port``, or ``None``.

        The fence is ``""`` for its own launch, else that of another launch of the same
        server it is in (a host-wide forward that launch started, say). ``table``: reused.
        """

        if table is None and not _LINUX:
            table = connections()
            if table is None:
                return None
        container = self._container(server, quiet=quiet)
        address = own_listener(server.pid, port, container, table, quiet=quiet)
        if address is not None:
            return address, ""
        with self._lock:
            keep = {entry.fence for entry in self._published.values() if entry.fence}
        found = self.fences.listener(server.identity, port, table, keep=keep)
        if found is None:
            return None
        fence, address = found
        if not quiet:
            logger.info(
                "fence loopback listener in another launch via=server_identity port=%s "
                "fence=%s agent=%s",
                port,
                fence,
                server.pid,
            )
        return address, fence

    def _adopt(self, entry: _Published, server: _Server, address: str, fence: str = "") -> None:
        """Hand ``entry``'s host listeners to ``server``, a relaunch of the server it was for."""

        with self._lock:
            entry.server = server
            entry.address = address
            entry.fence = fence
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
            for server in servers:
                self.fences.note_launch(server.identity, server.pid, server.container)
            if not entries:
                continue
            table = connections()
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
        others = [s for s in servers if entry.held_by(s) and s is not running]
        candidates = ([running] if running is not None else []) + others
        for server in candidates:
            found = self._locate(server, entry.port, table, quiet=True)
            if found is not None:
                address, fence = found
                if not entry.listening or entry.server is not server or entry.fence != fence:
                    self._reopen(entry, server, address, fence)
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

    def _reopen(self, entry: _Published, server: _Server, address: str, fence: str = "") -> bool:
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
        self._adopt(entry, server, address, fence)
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
            # Every launch it was given to forgets it: the running one, and any other
            # lineage's it was handed to (:meth:`_hand`). An agent ignores a host port it
            # does not hold.
            told = [s for s in self._servers.values() if entry.held_by(s)]
            if entry.server is not None and entry.server not in told:
                told.append(entry.server)
            identity = self._identities.get(entry.token, entry.token)
            self._changed.notify_all()
        if host_port:
            self.host_ports.drop(identity, entry.port, host_port)
        for listener in listeners:
            _close_listener(listener)
        for server in told if host_port else []:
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
        server, address, fence = target
        try:
            inner = self.dial(server, address, entry.port, _DIAL_S, fence)
        except OSError as exc:
            logger.warning(
                "fence loopback dial failed reason=dial_error port=%s error=%r", entry.port, exc
            )
            conn.close()
            return
        conn.settimeout(None)
        if pump().hand_off(KIND_SPLICE, (conn, inner)) is None:
            logger.warning(
                "fence loopback relay refused reason=%s port=%s (the byte pump did not take it)",
                REASON_PUMP_STOPPED,
                entry.port,
            )
            conn.close()
            inner.close()

    def _target(self, entry: _Published) -> tuple[_Server, str, str] | None:
        """The running server, address and fence to dial for ``entry``, or ``None`` to refuse.

        While the server is gone the connection waits for its relaunch, which the person
        sees and can stop. A relaunch that has not listened on the port :data:`_ADOPT_S`
        after it started has dropped it (the forward ended with its job, say): refused, as a
        closed port. With no relaunch :data:`_RELAUNCH_WAIT_S` after the server went (its
        connector was turned off, say), the port is closed and the connection refused.
        """

        while True:
            with self._lock:
                if entry.server is not None:
                    return entry.server, entry.address, entry.fence
                relaunched = [s for s in self._servers.values() if entry.held_by(s)]
                gone = entry.gone
            if not relaunched and gone is not None and time.monotonic() - gone > _RELAUNCH_WAIT_S:
                self._release(entry, "no_relaunch")
                return None
            for server in relaunched:
                found = self._locate(server, entry.port)
                if found is not None:
                    self._adopt(entry, server, *found)
                    return server, *found
            now = time.monotonic()
            if relaunched and all(now - s.started > _ADOPT_S for s in relaunched):
                logger.info(
                    "fence loopback refused reason=not_listening_after_relaunch port=%s",
                    entry.port,
                )
                return None
            with self._lock:
                self._changed.wait(0.5)

    def dial(
        self, server: _Server, address: str, port: int, timeout: float, fence: str = ""
    ) -> socket.socket:
        """A connection to ``address:port`` made inside ``server``'s fence, or ``fence``.

        On Windows an agent makes it from inside the container (for ``fence``, the agent of a
        launch of the same server in it); on Linux, where the agent runs outside, a helper
        joins the launch's network namespace (or ``fence``'s) and makes it there.

        Raises:
            OSError: The agent could not connect, or did not answer in time.
        """

        if _LINUX:
            from clio_agent.runtime import fence_service  # noqa: PLC0415

            if fence:
                target = self.fences.namespace(fence)
                if target is None:
                    raise OSError(f"no process is left in the fence of port {port}")
                return fence_service.connect_in_namespace(target, port, timeout, address)
            found = fence_service.launch_listener(server.pid, port)
            if found is None:
                raise OSError(f"the fenced server does not listen on port {port}")
            return fence_service.connect_in_namespace(found[0], port, timeout, found[1])
        if fence:
            with self._lock:
                servers = list(self._servers.values())
            server = dial_launch(fence, server, servers)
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
            address = own_listener(server.pid, port, self._container(server))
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
            from clio_agent.runtime.fence_loopback_ports import default_path  # noqa: PLC0415

            _PUBLISHER = LoopbackPublisher(default_path())
        return _PUBLISHER


def wrap_publishing(
    command: str, args: list[str], state: Any, lineage: str = "", identity: str = ""
) -> tuple[str, list[str], dict[str, str], str]:
    """``(command, args, env, token)``: ``command`` behind the agent on a publishing fence.

    On Windows ``command`` is the server's own argv (the agent runs inside the container); on
    Linux it is the whole fenced argv (the agent runs outside, around the fence: see
    :data:`AGENT_OUTSIDE`). Elsewhere the argv is unchanged, with no env and an empty token.
    ``lineage``, ``identity``: register.
    """

    if not publishing_applies(state):
        return command, list(args), {}, ""
    try:
        owner = publisher()
    except OSError as exc:
        logger.warning("fence loopback publishing unavailable reason=listen_error error=%r", exc)
        return command, list(args), {}, ""
    token = owner.register(lineage, identity)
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

    if _PUBLISHER is None or (found := _PUBLISHER.find(port)) is None or found[0].pid != pid:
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
    "AGENT_OUTSIDE",
    "LoopbackPublisher",
    "connect",
    "find_server",
    "publisher",
    "publishing_active",
    "publishing_applies",
    "wrap_publishing",
]
