"""Copy the bytes of CLIO's network forwards in a process of their own.

CLIO's chokepoint (:mod:`net_chokepoint`), its UDP route (:mod:`net_udp`) and the fence's
loopback publisher (:mod:`fence_loopback`) decide each connection in the server process: they
read the request, consult the gate (which may ask the person), dial and record. The bytes then
flow here, in a pump process running ``selectors`` loops, so a busy server (a heavy request
holding the interpreter) never stalls a live link such as a ParaView view over an frp forward.

The server hands each established connection over one control channel: on Windows as
``socket.share`` data, elsewhere as file descriptors over an ``AF_UNIX`` socket pair, behind
one function pair (:func:`send_message` and :class:`MessageReader`). Each message is a 4-byte
big-endian length and a JSON object. The pump reports back a transport error cutting a
connection (``cut``), each connection's end with the bytes copied each way and why
(``closed``), and for a UDP tunnel each new destination (``udp_decide``), which the server's
gate decides (``udp_verdict``); an allowed destination is then carried without asking again.

The pump exits when its control channel closes, so it never outlives the server. When it dies
the server records each of its connections closed with :data:`REASON_PUMP_EXITED` and starts a
new pump for the next one. When no pump can start, the same loops run in the server process
(:data:`REASON_PUMP_IN_PROCESS`, logged), so egress is never cut, nor carried here, silently.

Like :mod:`net_udp_client` it runs as a script on CLIO's interpreter in isolated mode, so it
imports only the standard library and its own folder.
"""

from __future__ import annotations

import atexit
import base64
import collections
import hmac
import ipaddress
import itertools
import json
import logging
import os
import queue
import secrets
import selectors
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from typing import Any, Optional

if __package__:
    from clio_agent.runtime import net_udp_client as _udp
else:  # a script in isolated mode: its folder is not on the path
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import net_udp_client as _udp  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

KIND_TUNNEL = "tunnel"
KIND_SPLICE = "splice"
KIND_UDP = "udp"

#: Both directions finished.
REASON_ENDED = "ended"
#: The upstream finished and the client was still sending after :data:`TUNNEL_GRACE_S`.
REASON_GRACE_EXPIRED = "grace_expired"
#: The server closed it (its owner stopped).
REASON_CLOSED_LOCALLY = "closed_locally"
REASON_PUMP_EXITED = "net_pump_exited"
REASON_PUMP_SPAWN_FAILED = "net_pump_spawn_failed"
REASON_PUMP_UNRESPONSIVE = "net_pump_unresponsive"
REASON_PUMP_IN_PROCESS = "net_pump_in_process"
REASON_PUMP_STOPPED = "net_pump_stopped"

TUNNEL_LOGGER = "clio_agent.runtime.net_chokepoint"
UDP_LOGGER = "clio_agent.runtime.net_udp"

#: How long a tunnel's client->upstream direction may go on once the upstream has finished.
TUNNEL_GRACE_S = 1.0
#: Distinct destinations one UDP tunnel may reach; beyond it new ones are dropped (typed log).
MAX_DESTINATIONS = 4096
#: Datagrams one destination keeps while its decision is pending (the newest; older ones drop).
MAX_HELD = 4
#: Destinations one tunnel may have awaiting a decision at once; beyond it a new destination's
#: datagram is dropped (typed log) and the destination is decided when it is sent to again.
MAX_DECIDING = 256

_CHUNK = 64 * 1024
_MAX_DATAGRAM = 65535
#: Bytes queued toward a UDP tunnel's client before its socket stops being read (the kernel
#: then drops datagrams, as it did when the relay blocked on a slow client).
_UDP_BACKLOG = 1 << 20
#: Connections per loop. Windows ``select`` takes at most 512 sockets, so loops are added.
_LOOP_CONNS = 200 if sys.platform == "win32" else 0
_HEADER = struct.Struct("!I")
_MAX_MESSAGE = 1 << 20
_HELLO_S = 15.0
_ACK_S = 10.0
_STOP_S = 3.0
_RESPAWN_BACKOFF_S = 30.0

Report = dict[str, Any]
Handler = Callable[[Report], None]


# --- the control channel ------------------------------------------------------------------- #
def send_message(
    chan: socket.socket, message: Report, socks: Sequence[socket.socket] = (), pid: int = 0
) -> None:
    """Write one message on ``chan``, carrying ``socks`` to the process ``pid``.

    Windows carries each socket as ``socket.share(pid)`` data in the message; elsewhere their
    file descriptors ride with the message's bytes. Not thread-safe: callers serialize.
    """
    message = dict(message)
    fds: list[int] = []
    if socks:
        if sys.platform == "win32":
            try:
                message["shares"] = [
                    base64.b64encode(sock.share(pid)).decode("ascii")  # type: ignore[attr-defined]
                    for sock in socks
                ]
            except OSError as exc:
                raise ValueError(f"cannot share the socket: {exc!r}") from exc
        else:
            message["fds"] = len(socks)
            fds = [sock.fileno() for sock in socks]
            if min(fds) < 0:
                raise ValueError("cannot pass a closed socket")
    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    frame = _HEADER.pack(len(body)) + body
    if fds:
        sent = socket.send_fds(chan, [frame], fds)  # type: ignore[attr-defined]  # POSIX only
        if sent < len(frame):
            chan.sendall(frame[sent:])
    else:
        chan.sendall(frame)


class MessageReader:
    """Read the messages :func:`send_message` writes, with the sockets each carries."""

    def __init__(self, chan: socket.socket) -> None:
        self._chan = chan
        self._buffer = bytearray()
        self._fds: collections.deque[int] = collections.deque()

    def read(self) -> Optional[tuple[Report, list[socket.socket]]]:
        """The next message and its sockets; ``None`` at end of channel.

        A socket that cannot be taken over leaves ``"error"`` in the message.

        Raises:
            OSError: The channel failed.
            ValueError: A message was malformed.
        """
        while True:
            if len(self._buffer) >= _HEADER.size:
                (size,) = _HEADER.unpack_from(self._buffer)
                if size > _MAX_MESSAGE:
                    raise ValueError(f"control message too large: {size}")
                end = _HEADER.size + size
                if len(self._buffer) >= end:
                    message = json.loads(bytes(self._buffer[_HEADER.size : end]))
                    del self._buffer[:end]
                    if not isinstance(message, dict):
                        raise ValueError("control message is not an object")
                    return message, self._take(message)
            if sys.platform == "win32":
                data = self._chan.recv(65536)
            else:
                data, fds, _flags, _address = socket.recv_fds(self._chan, 65536, 16)
                self._fds.extend(fds)
            if not data:
                for fd in self._fds:
                    _close_fd(fd)
                self._fds.clear()
                return None
            self._buffer += data

    def _take(self, message: Report) -> list[socket.socket]:
        socks: list[socket.socket] = []
        shares = message.pop("shares", None) or []
        count = int(message.pop("fds", 0) or 0)
        try:
            for share in shares:
                socks.append(socket.fromshare(base64.b64decode(share)))  # type: ignore[attr-defined]
            for _ in range(count):
                socks.append(socket.socket(fileno=self._fds.popleft()))
        except (OSError, ValueError, IndexError) as exc:
            message["error"] = repr(exc)
            for sock in socks:
                _close(sock)
            socks = []
        return socks


# --- the loops ----------------------------------------------------------------------------- #
class Engine:
    """Carries handed-over connections on ``selectors`` loops; reports through ``emit``.

    The pump process runs one; the server runs one only when no pump can start.
    """

    def __init__(self, emit: Callable[[Report], None], level: int = logging.INFO) -> None:
        self.emit = emit
        self._level = level
        self._lock = threading.Lock()
        self._loops: list[_Loop] = []
        self._where: dict[int, _Loop] = {}

    def log(self, name: str, level: int, text: str, *args: object) -> None:
        if level >= self._level:
            self.emit({"op": "log", "logger": name, "level": level, "msg": text % args})

    def adopt(self, conn_id: int, kind: str, socks: Sequence[socket.socket], meta: Report) -> None:
        """Start carrying ``socks`` as connection ``conn_id``. Raises ``ValueError``/``OSError``."""
        if kind in (KIND_TUNNEL, KIND_SPLICE) and len(socks) == 2:
            conn: _Conn = _Stream(
                self, conn_id, kind, socks[0], socks[1], str(meta.get("host", ""))
            )
        elif kind == KIND_UDP and len(socks) == 1:
            conn = _Udp(self, conn_id, socks[0], str(meta.get("child", "")))
        else:
            raise ValueError(f"cannot carry {kind!r} with {len(socks)} sockets")
        for sock in socks:
            sock.setblocking(False)
        with self._lock:
            open_loops = [
                loop for loop in self._loops if not _LOOP_CONNS or loop.load < _LOOP_CONNS
            ]
            if open_loops:
                loop = min(open_loops, key=lambda candidate: candidate.load)
            else:
                loop = _Loop(self)
                self._loops.append(loop)
            loop.load += 1
            self._where[conn_id] = loop
        loop.post(("add", conn))

    def command(self, message: Report) -> None:
        """Pass a server command (``close``, ``udp_open``, ``udp_verdict``) to its connection."""
        try:
            conn_id = int(message.get("id", 0))
        except (TypeError, ValueError):
            return
        with self._lock:
            loop = self._where.get(conn_id)
        if loop is not None:
            loop.post(("command", message))

    def ended(self, conn_id: int, loop: _Loop) -> None:
        with self._lock:
            if self._where.pop(conn_id, None) is not None:
                loop.load -= 1

    def close_all(self, timeout: float = _STOP_S) -> None:
        """Close every connection (each reports ``closed_locally``) and end the loops."""
        with self._lock:
            loops = list(self._loops)
            self._loops.clear()
        done = []
        for loop in loops:
            event = threading.Event()
            loop.post(("stop", event))
            done.append(event)
        deadline = time.monotonic() + timeout
        for event in done:
            event.wait(max(0.0, deadline - time.monotonic()))


class _Loop:
    """One ``selectors`` loop and the connections it carries."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.load = 0
        self.selector = selectors.DefaultSelector()
        self._wake_in, self._wake_out = socket.socketpair()
        self._wake_in.setblocking(False)
        self._wake_out.setblocking(False)
        self.selector.register(self._wake_in, selectors.EVENT_READ, None)
        self._posted: collections.deque[tuple[str, Any]] = collections.deque()
        self._conns: dict[int, _Conn] = {}
        self._timers: dict[int, float] = {}
        self._running = True
        threading.Thread(target=self._run, name="clio-net-pump-loop", daemon=True).start()

    def post(self, item: tuple[str, Any]) -> None:
        self._posted.append(item)
        try:
            self._wake_out.send(b"\0")
        except OSError:
            pass  # a full wake pipe already wakes the loop

    def timer(self, conn: _Conn, deadline: float) -> None:
        self._timers[conn.id] = deadline

    def ended(self, conn: _Conn) -> None:
        self._conns.pop(conn.id, None)
        self._timers.pop(conn.id, None)
        self.engine.ended(conn.id, self)

    def _run(self) -> None:
        try:
            while self._running:
                timeout = None
                if self._timers:
                    timeout = max(0.0, min(self._timers.values()) - time.monotonic())
                for key, mask in self.selector.select(timeout):
                    if key.data is None:
                        self._drain_wake()
                        continue
                    conn: _Conn = key.data
                    if not conn.closed:
                        conn.ready(key.fileobj, mask)  # type: ignore[arg-type]
                self._run_posted()
                self._run_timers()
        except Exception as exc:  # noqa: BLE001 — a loop failure ends its connections, typed
            self.engine.log(TUNNEL_LOGGER, logging.ERROR, "net pump loop failed error=%r", exc)
            for conn in list(self._conns.values()):
                conn.close(REASON_CLOSED_LOCALLY)
        finally:
            self.selector.close()
            _close(self._wake_in)
            _close(self._wake_out)

    def _drain_wake(self) -> None:
        try:
            while self._wake_in.recv(4096):
                pass
        except OSError:
            pass

    def _run_posted(self) -> None:
        while self._posted:
            action, value = self._posted.popleft()
            if action == "add":
                self._conns[value.id] = value
                value.attach(self)
            elif action == "command":
                conn = self._conns.get(int(value.get("id", 0)))
                if conn is not None:
                    conn.command(value)
            elif action == "stop":
                for conn in list(self._conns.values()):
                    conn.close(REASON_CLOSED_LOCALLY)
                self._running = False
                value.set()

    def _run_timers(self) -> None:
        now = time.monotonic()
        for conn_id, deadline in list(self._timers.items()):
            if deadline <= now:
                self._timers.pop(conn_id, None)
                conn = self._conns.get(conn_id)
                if conn is not None:
                    conn.expire()


class _Conn:
    """A carried connection: its sockets' selector interest and its single ``closed`` report."""

    def __init__(self, engine: Engine, conn_id: int) -> None:
        self.engine = engine
        self.id = conn_id
        self.loop: Optional[_Loop] = None
        self.closed = False
        self._masks: dict[socket.socket, int] = {}

    def attach(self, loop: _Loop) -> None:
        self.loop = loop
        self.refresh()

    def sockets(self) -> Iterable[socket.socket]:
        raise NotImplementedError

    def refresh(self) -> None:
        raise NotImplementedError

    def ready(self, sock: socket.socket, mask: int) -> None:
        raise NotImplementedError

    def command(self, message: Report) -> None:
        if message.get("op") == "close":
            self.close(REASON_CLOSED_LOCALLY)

    def expire(self) -> None:
        """A timer this connection set has run out."""

    def counts(self) -> Report:
        return {}

    def watch(self, sock: socket.socket, mask: int) -> None:
        old = self._masks.get(sock, 0)
        if old == mask or self.loop is None:
            return
        if not old:
            self.loop.selector.register(sock, mask, self)
        elif not mask:
            self.loop.selector.unregister(sock)
        else:
            self.loop.selector.modify(sock, mask, self)
        if mask:
            self._masks[sock] = mask
        else:
            self._masks.pop(sock, None)

    def close(self, reason: str) -> None:
        if self.closed:
            return
        self.closed = True
        if self.loop is not None:
            for sock in list(self._masks):
                try:
                    self.loop.selector.unregister(sock)
                except (KeyError, ValueError, OSError):
                    pass
        self._masks.clear()
        for sock in self.sockets():
            _close(sock)
        if self.loop is not None:
            self.loop.ended(self)
        self.engine.emit({"op": "closed", "id": self.id, "reason": reason, **self.counts()})


class _Direction:
    __slots__ = ("src", "dst", "name", "pending", "done", "count")

    def __init__(self, src: socket.socket, dst: socket.socket, name: str) -> None:
        self.src = src
        self.dst = dst
        self.name = name
        self.pending = b""
        self.done = False
        self.count = 0


class _Stream(_Conn):
    """A TCP pair copied both ways.

    A chokepoint ``tunnel`` (client, upstream) keeps its response direction to its end and
    gives the request direction :data:`TUNNEL_GRACE_S` after it, then closes; a transport
    error is reported as ``cut``. A fence ``splice`` copies both ways to their ends, quietly.
    A direction reads its source only once its last chunk is delivered, so a slow reader slows
    its sender as a blocking copy did.
    """

    def __init__(
        self,
        engine: Engine,
        conn_id: int,
        kind: str,
        client: socket.socket,
        upstream: socket.socket,
        host: str = "",
    ) -> None:
        super().__init__(engine, conn_id)
        self.kind = kind
        self.host = host
        self.client = client
        self.upstream = upstream
        self.up = _Direction(client, upstream, "client->upstream")
        self.down = _Direction(upstream, client, "upstream->client")
        self._grace = False

    def sockets(self) -> Iterable[socket.socket]:
        return (self.client, self.upstream)

    def counts(self) -> Report:
        return {"up": self.up.count, "down": self.down.count}

    def refresh(self) -> None:
        masks = {self.client: 0, self.upstream: 0}
        for direction in (self.up, self.down):
            if direction.done:
                continue
            if direction.pending:
                masks[direction.dst] |= selectors.EVENT_WRITE
            else:
                masks[direction.src] |= selectors.EVENT_READ
        for sock, mask in masks.items():
            self.watch(sock, mask)

    def ready(self, sock: socket.socket, mask: int) -> None:
        for direction in (self.up, self.down):
            if direction.done or self.closed:
                continue
            if direction.pending:
                if sock is direction.dst and mask & selectors.EVENT_WRITE:
                    self._send(direction)
            elif sock is direction.src and mask & selectors.EVENT_READ:
                self._receive(direction)
        if self.closed:
            return
        if self.up.done and self.down.done:
            self.close(REASON_ENDED)
            return
        if self.kind == KIND_TUNNEL and self.down.done and not self._grace and self.loop:
            self._grace = True
            self.loop.timer(self, time.monotonic() + TUNNEL_GRACE_S)
        self.refresh()

    def expire(self) -> None:
        if self.closed or self.up.done:
            return
        self.engine.log(
            TUNNEL_LOGGER,
            logging.DEBUG,
            "net tunnel relay ended reason=tunnel_closed_locally direction=%s host=%s",
            self.up.name,
            self.host,
        )
        self.close(REASON_GRACE_EXPIRED)

    def _receive(self, direction: _Direction) -> None:
        try:
            data = direction.src.recv(_CHUNK)
        except (BlockingIOError, InterruptedError):
            return
        except OSError as exc:
            self._finish(direction, exc)
            return
        if not data:
            self._finish(direction)
            return
        direction.pending = data
        self._send(direction)

    def _send(self, direction: _Direction) -> None:
        try:
            sent = direction.dst.send(direction.pending)
        except (BlockingIOError, InterruptedError):
            return
        except OSError as exc:
            self._finish(direction, exc)
            return
        direction.count += sent
        direction.pending = direction.pending[sent:]

    def _finish(self, direction: _Direction, error: Optional[BaseException] = None) -> None:
        direction.done = True
        direction.pending = b""
        if error is not None and self.kind == KIND_TUNNEL:
            self.engine.emit(
                {"op": "cut", "id": self.id, "direction": direction.name, "error": repr(error)}
            )
        try:
            direction.dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class _Udp(_Conn):
    """One UDP tunnel: its framed client stream, its one UDP socket and its destinations.

    The server decides each new destination; until then it keeps the newest few datagrams.
    Only datagrams from an address the tunnel has sent to are delivered back.
    """

    def __init__(self, engine: Engine, conn_id: int, client: socket.socket, child: str) -> None:
        super().__init__(engine, conn_id)
        self.client = client
        self.child = child
        self.sock: Optional[socket.socket] = None
        self.pinned = False
        self._inbox = bytearray()
        self._outbox = bytearray()
        #: ``(host, port)`` → the sockaddr to send to, or ``None`` when refused/unresolvable.
        self._destinations: dict[tuple[str, int], Optional[tuple]] = {}
        #: ``(host, port)`` awaiting a decision → its newest datagrams.
        self._held: dict[tuple[str, int], collections.deque[bytes]] = {}
        self._peers: set[str] = set()
        self.sent = 0
        self.received = 0
        self.unsolicited = 0
        self.dropped_undecided = 0

    def sockets(self) -> Iterable[socket.socket]:
        return (self.client, self.sock) if self.sock is not None else (self.client,)

    def counts(self) -> Report:
        return {
            "sent": self.sent,
            "received": self.received,
            "unsolicited": self.unsolicited,
            "dropped_undecided": self.dropped_undecided,
        }

    def refresh(self) -> None:
        self.watch(
            self.client, selectors.EVENT_READ | (selectors.EVENT_WRITE if self._outbox else 0)
        )
        if self.sock is not None:
            self.watch(self.sock, selectors.EVENT_READ if len(self._outbox) < _UDP_BACKLOG else 0)

    def ready(self, sock: socket.socket, mask: int) -> None:
        if sock is self.client:
            if mask & selectors.EVENT_WRITE:
                self._flush()
            if not self.closed and mask & selectors.EVENT_READ:
                self._read_client()
        elif sock is self.sock and mask & selectors.EVENT_READ:
            self._read_peers()
        if not self.closed:
            self.refresh()

    def command(self, message: Report) -> None:
        op = message.get("op")
        if op == "udp_open":
            if self.sock is None:
                self._open(_sockaddr(message.get("sockaddr")))
            else:
                self._bound()
        elif op == "udp_verdict":
            host = str(message.get("host", ""))
            port = int(message.get("port", 0))
            sockaddr = message.get("sockaddr")
            self._settle(
                (host.lower(), port),
                _sockaddr(sockaddr) if sockaddr else None,
                str(message.get("ip", "")),
                host,
                port,
            )
        else:
            super().command(message)
        if not self.closed:
            self.refresh()

    def _read_client(self) -> None:
        try:
            data = self.client.recv(_CHUNK)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self.close(REASON_ENDED)
            return
        if not data:
            self.close(REASON_ENDED)
            return
        self._inbox += data
        while len(self._inbox) >= 2 and not self.closed:
            size = int.from_bytes(self._inbox[:2], "big")
            if len(self._inbox) < 2 + size:
                break
            datagram = bytes(self._inbox[2 : 2 + size])
            del self._inbox[: 2 + size]
            self._outbound(datagram)

    def _outbound(self, datagram: bytes) -> None:
        try:
            host, port, payload = _udp.decode_datagram(datagram)
        except ValueError as exc:
            self.engine.log(
                UDP_LOGGER,
                logging.DEBUG,
                "net udp datagram dropped reason=udp_bad_datagram error=%s",
                exc,
            )
            return
        key = (host.lower(), port)
        if key not in self._destinations:
            self._hold(key, host, port, payload)
            return
        sockaddr = self._destinations[key]
        if sockaddr is not None and self.sock is not None:
            self._send(self.sock, sockaddr, payload, host, port)

    def _hold(self, key: tuple[str, int], host: str, port: int, payload: bytes) -> None:
        """Keep a datagram for a destination not decided yet, asking the server once."""
        held = self._held.get(key)
        if held is not None:
            if len(held) == MAX_HELD:
                self.dropped_undecided += 1
            held.append(payload)
            return
        reason = ""
        if len(self._destinations) + len(self._held) >= MAX_DESTINATIONS:
            reason = "udp_destination_cap"
        elif len(self._held) >= MAX_DECIDING:
            reason = "udp_deciding_cap"
        if reason:
            self.dropped_undecided += 1
            self.engine.log(
                UDP_LOGGER,
                logging.WARNING,
                "net udp destination dropped reason=%s child=%s host=%s port=%d",
                reason,
                self.child,
                host,
                port,
            )
            return
        self._held[key] = collections.deque([payload], maxlen=MAX_HELD)
        self.engine.emit({"op": "udp_decide", "id": self.id, "host": host, "port": port})

    def _settle(
        self,
        key: tuple[str, int],
        sockaddr: Optional[tuple],
        ip: str,
        host: str,
        port: int,
    ) -> None:
        """Store a decision and send the datagrams kept for it, before any later one."""
        held = list(self._held.pop(key, ()))
        sock = self.sock
        if sockaddr is not None and sock is None:
            sock = self._open(sockaddr)
            if sock is None:
                self._destinations[key] = None
                return
        self._destinations[key] = sockaddr
        if sockaddr is None or sock is None:
            self.dropped_undecided += len(held)
            return
        self._peers.add(ip)
        for payload in held:
            self._send(sock, sockaddr, payload, host, port)

    def _open(self, sockaddr: tuple) -> Optional[socket.socket]:
        """The tunnel's socket, bound to the route source toward its first ``sockaddr``.

        A socket that cannot be bound ends the tunnel.
        """
        source = self._route_source(sockaddr)
        try:
            try:
                sock = _bind_socket(source)
                self.pinned = source is not None
            except OSError as exc:
                if source is None:
                    raise
                self.engine.log(
                    UDP_LOGGER,
                    logging.WARNING,
                    "net udp source not pinned reason=udp_source_bind_failed child=%s "
                    "source=%s error=%r",
                    self.child,
                    source[0],
                    exc,
                )
                sock = _bind_socket()
        except OSError as exc:
            self.engine.log(
                UDP_LOGGER,
                logging.WARNING,
                "net udp association closed reason=udp_bind_failed child=%s error=%r",
                self.child,
                exc,
            )
            self.engine.emit({"op": "udp_bound", "id": self.id, "ok": False})
            self.close(REASON_ENDED)
            return None
        sock.setblocking(False)
        self.sock = sock
        self._bound()
        return sock

    def _bound(self) -> None:
        if self.sock is None:
            return
        local = self.sock.getsockname()
        self.engine.emit(
            {
                "op": "udp_bound",
                "id": self.id,
                "ok": True,
                "family": int(self.sock.family),
                "pinned": self.pinned,
                "local": [str(local[0]), int(local[1])],
            }
        )

    def _route_source(self, sockaddr: tuple) -> Optional[tuple]:
        """The local address the routing table sends ``sockaddr``'s datagrams from (no packet
        leaves: a UDP ``connect`` only picks the route), or ``None`` when there is none."""
        family = socket.AF_INET6 if len(sockaddr) == 4 else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as probe:
                probe.connect(sockaddr)
                local = probe.getsockname()
        except OSError as exc:
            self.engine.log(
                UDP_LOGGER,
                logging.INFO,
                "net udp route source unknown reason=udp_no_route error=%r",
                exc,
            )
            return None
        address = ipaddress.ip_address(str(local[0]).split("%", 1)[0])
        if address.is_loopback or address.is_unspecified:
            return None
        return (local[0], 0) if family == socket.AF_INET else (local[0], 0, 0, local[3])

    def _send(
        self, sock: socket.socket, sockaddr: tuple, payload: bytes, host: str, port: int
    ) -> None:
        target = self._target(sock, sockaddr)
        if target is None:
            return
        try:
            sock.sendto(payload, target)
            self.sent += 1
        except OSError as exc:
            self.engine.log(
                UDP_LOGGER,
                logging.DEBUG,
                "net udp send failed reason=udp_send_failed host=%s port=%d error=%r",
                host,
                port,
                exc,
            )

    def _target(self, sock: socket.socket, sockaddr: tuple) -> Optional[tuple]:
        """``sockaddr`` as ``sock`` sends to it (IPv4 is mapped on a dual-stack socket)."""
        if len(sockaddr) == 2 and sock.family == socket.AF_INET6:
            return (f"::ffff:{sockaddr[0]}", sockaddr[1], 0, 0)
        if len(sockaddr) == 4 and sock.family == socket.AF_INET:
            self.engine.log(
                UDP_LOGGER,
                logging.INFO,
                "net udp destination unreachable reason=udp_family host=%s",
                sockaddr[0],
            )
            return None
        return sockaddr

    def _read_peers(self) -> None:
        sock = self.sock
        if sock is None:
            return
        for _ in range(64):
            if len(self._outbox) >= _UDP_BACKLOG:
                break
            try:
                payload, sender = sock.recvfrom(_MAX_DATAGRAM)
            except (BlockingIOError, InterruptedError):
                break
            except ConnectionResetError:
                continue  # Windows: an earlier datagram's ICMP port-unreachable, not a close
            except OSError:
                self.close(REASON_ENDED)
                return
            ip = _udp._plain_ip(str(sender[0]))
            if ip not in self._peers:
                self.unsolicited += 1
                continue
            try:
                datagram = _udp.encode_datagram(ip, int(sender[1]), payload)
                if len(datagram) > _MAX_DATAGRAM:
                    raise ValueError("datagram too large")
            except ValueError:
                self.close(REASON_ENDED)
                return
            self._outbox += struct.pack("!H", len(datagram)) + datagram
            self.received += 1
        self._flush()

    def _flush(self) -> None:
        if not self._outbox or self.closed:
            return
        try:
            sent = self.client.send(self._outbox)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self.close(REASON_ENDED)
            return
        del self._outbox[:sent]


def _bind_socket(source: Optional[tuple] = None) -> socket.socket:
    """A UDP socket bound to ``source``; without one, a wildcard socket for IPv4 and IPv6
    destinations (IPv4 only where IPv6 is off)."""
    if source is not None:
        family = socket.AF_INET6 if len(source) == 4 else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_DGRAM)
        try:
            sock.bind(source)
        except OSError:
            sock.close()
            raise
        return sock
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            sock.bind(("::", 0))
        except OSError:
            sock.close()
            raise
        return sock
    except OSError:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("0.0.0.0", 0))
        return sock


def _sockaddr(value: Any) -> tuple:
    """A sockaddr carried as a JSON list."""
    if not isinstance(value, (list, tuple)) or len(value) not in (2, 4):
        raise ValueError(f"not a sockaddr: {value!r}")
    return (str(value[0]), *(int(part) for part in value[1:]))


def _close(sock: socket.socket) -> None:
    try:
        sock.close()
    except OSError:
        pass


def _close_fd(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


# --- the pump process ---------------------------------------------------------------------- #
def _write_reports(chan: socket.socket, reports: queue.SimpleQueue) -> None:
    while True:
        report = reports.get()
        if report is None:
            return
        try:
            send_message(chan, report)
        except OSError:
            return  # the server is gone; the control reader sees the end and exits


def main(argv: Sequence[str]) -> int:
    """Run the pump: ``--fd N`` (POSIX) or ``--port N`` with the token on stdin (Windows)."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the server decides when the pump ends
    options = dict(zip(argv[::2], argv[1::2], strict=False))
    level = int(options.get("--level", logging.INFO))
    hello: Report = {"op": "hello", "pid": os.getpid()}
    if "--fd" in options:
        chan = socket.socket(fileno=int(options["--fd"]))
    else:
        hello["token"] = sys.stdin.readline().strip()
        chan = socket.create_connection(("127.0.0.1", int(options["--port"])), timeout=_HELLO_S)
        chan.settimeout(None)
    send_message(chan, hello)
    reports: queue.SimpleQueue = queue.SimpleQueue()
    writer = threading.Thread(target=_write_reports, args=(chan, reports), daemon=True)
    writer.start()
    engine = Engine(reports.put, level)
    reader = MessageReader(chan)
    try:
        while True:
            try:
                got = reader.read()
            except (OSError, ValueError):
                break
            if got is None:
                break
            message, socks = got
            op = message.get("op")
            if op == "adopt":
                error = str(message.get("error", ""))
                if not error:
                    try:
                        engine.adopt(
                            int(message["id"]), str(message.get("kind", "")), socks, message
                        )
                    except (KeyError, OSError, ValueError) as exc:
                        error = repr(exc)
                if error:
                    for sock in socks:
                        _close(sock)
                reports.put(
                    {"op": "adopted", "id": message.get("id"), "ok": not error, "error": error}
                )
            elif op == "shutdown":
                break
            else:
                engine.command(message)
    finally:
        engine.close_all()
        reports.put(None)
        writer.join(timeout=_STOP_S)
        _close(chan)
    return 0


# --- the server's side --------------------------------------------------------------------- #
class _Process:
    """One running pump process and its control channel."""

    def __init__(
        self,
        client: PumpClient,
        popen: subprocess.Popen,
        chan: socket.socket,
        reader: MessageReader,
        pid: int,
    ) -> None:
        self.client = client
        self.popen = popen
        self.chan = chan
        self.pid = pid
        self.alive = True
        self.stopping = False
        self._reader = reader
        self._send_lock = threading.Lock()
        self._acks: dict[int, tuple[threading.Event, list[bool]]] = {}
        self._acks_lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._read, name="clio-net-pump-reports", daemon=True
        )
        self._thread.start()
        if popen.stderr is not None:
            threading.Thread(
                target=self._drain_stderr,
                args=(popen.stderr,),
                name="clio-net-pump-stderr",
                daemon=True,
            ).start()

    @classmethod
    def spawn(cls, client: PumpClient) -> _Process:
        """Start a pump and wait for its hello. Raises ``OSError``/``ValueError``."""
        level = logging.getLogger(UDP_LOGGER).getEffectiveLevel()
        argv = [sys.executable, "-I", "-S", os.path.abspath(__file__), "--level", str(level)]
        if sys.platform == "win32":
            return cls._spawn_windows(client, argv)
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            popen = subprocess.Popen(  # noqa: S603 - CLIO's own interpreter and code
                [*argv, "--fd", str(theirs.fileno())],
                pass_fds=(theirs.fileno(),),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
        except BaseException:
            ours.close()
            raise
        finally:
            theirs.close()
        try:
            ours.settimeout(_HELLO_S)
            reader = MessageReader(ours)
            got = reader.read()
            if got is None or got[0].get("op") != "hello":
                raise OSError("the net pump closed before its hello")
            ours.settimeout(None)
            return cls(client, popen, ours, reader, int(got[0]["pid"]))
        except BaseException:
            ours.close()
            _reap(popen)
            raise

    @classmethod
    def _spawn_windows(cls, client: PumpClient, argv: list[str]) -> _Process:
        token = secrets.token_hex(16)
        with socket.create_server(("127.0.0.1", 0)) as listener:
            popen = subprocess.Popen(  # noqa: S603 - CLIO's own interpreter and code
                [*argv, "--port", str(listener.getsockname()[1])],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                assert popen.stdin is not None
                popen.stdin.write(token.encode("ascii") + b"\n")
                popen.stdin.close()
                deadline = time.monotonic() + _HELLO_S
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or popen.poll() is not None:
                        raise OSError("the net pump did not connect")
                    listener.settimeout(min(remaining, 0.5))
                    try:
                        chan, _peer = listener.accept()
                    except TimeoutError:
                        continue
                    chan.settimeout(max(0.1, deadline - time.monotonic()))
                    reader = MessageReader(chan)
                    try:
                        got = reader.read()
                    except (OSError, ValueError):
                        got = None
                    hello = got[0] if got else {}
                    if hello.get("op") == "hello" and hmac.compare_digest(
                        str(hello.get("token", "")), token
                    ):
                        chan.settimeout(None)
                        return cls(client, popen, chan, reader, int(hello["pid"]))
                    chan.close()
            except BaseException:
                _reap(popen)
                raise

    def adopt(self, conn_id: int, kind: str, socks: Sequence[socket.socket], meta: Report) -> bool:
        """Hand ``socks`` over; ``True`` once the pump holds them (the caller may close its
        own). ``False`` leaves them with the caller; a pump that never answers is ended."""
        event = threading.Event()
        slot: list[bool] = []
        with self._acks_lock:
            if not self.alive:
                return False
            self._acks[conn_id] = (event, slot)
        try:
            self.send({"op": "adopt", "id": conn_id, "kind": kind, **meta}, socks)
        except ValueError as exc:
            with self._acks_lock:
                self._acks.pop(conn_id, None)
            logger.warning("net pump hand-over failed reason=net_pump_adopt_failed error=%r", exc)
            return False
        except OSError:
            with self._acks_lock:
                self._acks.pop(conn_id, None)
            self.kill()
            return False
        if not event.wait(_ACK_S):
            with self._acks_lock:
                self._acks.pop(conn_id, None)
            logger.warning(
                "net pump ended reason=%s pid=%d (no answer to a hand-over in %.0fs)",
                REASON_PUMP_UNRESPONSIVE,
                self.pid,
                _ACK_S,
            )
            _audit(REASON_PUMP_UNRESPONSIVE, pid=self.pid)
            self.kill()
            return False
        return bool(slot and slot[0])

    def send(self, message: Report, socks: Sequence[socket.socket] = ()) -> None:
        with self._send_lock:
            send_message(self.chan, message, socks, self.pid)

    def _read(self) -> None:
        try:
            while True:
                got = self._reader.read()
                if got is None:
                    break
                message = got[0]
                if message.get("op") == "adopted":
                    with self._acks_lock:
                        waiting = self._acks.pop(int(message.get("id", 0)), None)
                    if waiting is not None:
                        waiting[1].append(bool(message.get("ok")))
                        waiting[0].set()
                    if not message.get("ok"):
                        logger.warning(
                            "net pump refused a connection reason=net_pump_adopt_failed error=%s",
                            message.get("error", ""),
                        )
                    continue
                self.client._dispatch(message)
        except (OSError, ValueError) as exc:
            if not self.stopping:
                logger.debug("net pump channel failed error=%r", exc)
        finally:
            with self._acks_lock:
                self.alive = False
                acks = list(self._acks.values())
                self._acks.clear()
            for event, _slot in acks:
                event.set()
            _close(self.chan)
            self.client._exited(self)

    def _drain_stderr(self, stream: Any) -> None:
        try:
            for line in stream:
                text = line.decode("utf-8", "replace").rstrip()
                if text:
                    logger.warning("net pump stderr pid=%d: %s", self.pid, text)
        except (OSError, ValueError):
            pass

    def stop(self) -> None:
        """Close every connection, then end the pump (bounded)."""
        self.stopping = True
        try:
            self.send({"op": "shutdown"})
        except OSError:
            pass
        self._thread.join(timeout=_STOP_S)
        self.kill()

    def kill(self) -> None:
        with self._acks_lock:
            self.alive = False
        try:
            self.chan.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        _close(self.chan)
        if self.popen.poll() is None and self.pid and self.pid != self.popen.pid:
            try:
                os.kill(self.pid, signal.SIGTERM)  # the venv launcher's child on Windows
            except OSError:
                pass
        _reap(self.popen)


class PumpClient:
    """The server's side of the pump: starts it on first use, hands it connections and routes
    its reports to each connection's handler."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._spawn_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._handlers: dict[int, Optional[Handler]] = {}
        self._owners: dict[int, object] = {}
        self._process: Optional[_Process] = None
        self._local: Optional[Engine] = None
        self._local_reports: Optional[queue.SimpleQueue] = None
        self._retry_at = 0.0
        self._stopping = False

    @property
    def pid(self) -> Optional[int]:
        """The running pump's pid, or ``None`` when none runs."""
        process = self._process
        return process.pid if process is not None and process.alive else None

    def hand_off(
        self,
        kind: str,
        socks: Sequence[socket.socket],
        on_event: Optional[Handler] = None,
        **meta: Any,
    ) -> Optional[int]:
        """Carry ``socks`` (connected) as one ``kind`` connection; its id, or ``None``.

        On success the pump holds the connection and ``socks`` are closed here (closing them
        again is harmless). ``on_event`` gets the connection's reports, ending with
        ``closed``; it runs on a reader thread, so it must not block. ``None`` (the client is
        stopping) leaves ``socks`` with the caller.
        """
        conn_id = next(self._ids)
        with self._lock:
            if self._stopping:
                return None
            self._handlers[conn_id] = on_event
        for _attempt in range(2):
            process = self._ensure_process()
            if process is None:
                break
            with self._lock:
                self._owners[conn_id] = process
            if process.adopt(conn_id, kind, socks, meta):
                for sock in socks:
                    _close(sock)
                return conn_id
            with self._lock:
                self._owners.pop(conn_id, None)
            if process.alive:
                break  # it refused this connection: carry it here instead
        return self._hand_off_locally(conn_id, kind, socks, meta)

    def _hand_off_locally(
        self, conn_id: int, kind: str, socks: Sequence[socket.socket], meta: Report
    ) -> Optional[int]:
        with self._lock:
            if self._stopping:
                self._handlers.pop(conn_id, None)
                return None
            if self._local is None:
                reports: queue.SimpleQueue = queue.SimpleQueue()
                threading.Thread(
                    target=self._dispatch_local,
                    args=(reports,),
                    name="clio-net-pump-local",
                    daemon=True,
                ).start()
                self._local_reports = reports
                self._local = Engine(reports.put, logging.getLogger(UDP_LOGGER).getEffectiveLevel())
            local = self._local
            self._owners[conn_id] = local
        logger.warning(
            "net pump unavailable reason=%s kind=%s (this connection is carried in the "
            "server process)",
            REASON_PUMP_IN_PROCESS,
            kind,
        )
        _audit(REASON_PUMP_IN_PROCESS, kind=kind)
        try:
            local.adopt(conn_id, kind, [sock.dup() for sock in socks], meta)
        except (OSError, ValueError) as exc:
            logger.warning(
                "net connection not carried reason=%s kind=%s error=%r",
                REASON_PUMP_IN_PROCESS,
                kind,
                exc,
            )
            with self._lock:
                self._handlers.pop(conn_id, None)
                self._owners.pop(conn_id, None)
            return None
        for sock in socks:
            _close(sock)
        return conn_id

    def carries(self, conn_id: int) -> bool:
        """Whether connection ``conn_id`` has not reported its end yet."""
        with self._lock:
            return conn_id in self._handlers

    def send(self, conn_id: int, message: Report) -> None:
        """Send a command for connection ``conn_id`` (dropped once it has ended)."""
        with self._lock:
            owner = self._owners.get(conn_id)
        message = {**message, "id": conn_id}
        if isinstance(owner, _Process):
            try:
                owner.send(message)
            except OSError:
                pass  # the pump is gone; its end reports this connection
        elif isinstance(owner, Engine):
            owner.command(message)

    def close(self, conn_id: int) -> None:
        """Close connection ``conn_id`` (it reports ``closed_locally``)."""
        self.send(conn_id, {"op": "close"})

    def _ensure_process(self) -> Optional[_Process]:
        with self._spawn_lock:
            with self._lock:
                if self._stopping:
                    return None
                process = self._process
            if process is not None and process.alive:
                return process
            if time.monotonic() < self._retry_at:
                return None
            try:
                process = _Process.spawn(self)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                self._retry_at = time.monotonic() + _RESPAWN_BACKOFF_S
                logger.warning(
                    "net pump not started reason=%s error=%r", REASON_PUMP_SPAWN_FAILED, exc
                )
                _audit(REASON_PUMP_SPAWN_FAILED, error=repr(exc))
                return None
            with self._lock:
                self._process = process
            logger.info("net pump started pid=%d", process.pid)
            _audit("net_pump_started", pid=process.pid)
            return process

    def _dispatch(self, report: Report) -> None:
        op = report.get("op")
        if op == "log":
            logging.getLogger(str(report.get("logger") or __name__)).log(
                int(report.get("level", logging.INFO)), "%s", report.get("msg", "")
            )
            return
        try:
            conn_id = int(report.get("id", 0))
        except (TypeError, ValueError):
            return
        with self._lock:
            handler = self._handlers.get(conn_id)
            if op == "closed":
                self._handlers.pop(conn_id, None)
                self._owners.pop(conn_id, None)
        if handler is None:
            return
        try:
            handler(report)
        except Exception:  # noqa: BLE001 — one handler must not end the report stream
            logger.warning("net pump report handler failed op=%s", op, exc_info=True)

    def _dispatch_local(self, reports: queue.SimpleQueue) -> None:
        while True:
            report = reports.get()
            if report is None:
                return
            self._dispatch(report)

    def _exited(self, process: _Process) -> None:
        """The pump's channel ended: every connection it held is closed."""
        with self._lock:
            if self._process is process:
                self._process = None
            ids = [conn_id for conn_id, owner in self._owners.items() if owner is process]
        reason = REASON_CLOSED_LOCALLY if process.stopping else REASON_PUMP_EXITED
        if not process.stopping:
            code = process.popen.poll()
            logger.warning(
                "net pump exited reason=%s pid=%d code=%s connections=%d "
                "(they are closed; the next connection starts a new pump)",
                REASON_PUMP_EXITED,
                process.pid,
                code,
                len(ids),
            )
            _audit(REASON_PUMP_EXITED, pid=process.pid, code=code, connections=len(ids))
            process.kill()  # a pump whose channel failed must not keep carrying bytes
        for conn_id in ids:
            self._dispatch({"op": "closed", "id": conn_id, "reason": reason})

    def stop(self) -> None:
        """Close every carried connection and end the pump (a later hand-off starts anew)."""
        with self._spawn_lock:
            with self._lock:
                self._stopping = True
                process, self._process = self._process, None
                local, self._local = self._local, None
                reports, self._local_reports = self._local_reports, None
            try:
                if process is not None:
                    process.stop()
                    self._exited(process)
                if local is not None:
                    local.close_all()
                if reports is not None:
                    reports.put(None)
                with self._lock:
                    left = list(self._handlers)
                for conn_id in left:
                    self._dispatch({"op": "closed", "id": conn_id, "reason": REASON_CLOSED_LOCALLY})
            finally:
                with self._lock:
                    self._stopping = False
                    self._retry_at = 0.0


def _reap(popen: subprocess.Popen) -> None:
    if popen.poll() is not None:
        _close_streams(popen)
        return
    try:
        popen.wait(timeout=_STOP_S)
    except subprocess.TimeoutExpired:
        popen.kill()
        try:
            popen.wait(timeout=_STOP_S)
        except subprocess.TimeoutExpired:
            return
    _close_streams(popen)


def _close_streams(popen: subprocess.Popen) -> None:
    for stream in (popen.stdin, popen.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def _audit(stage: str, **fields: Any) -> None:
    try:
        from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

        stream_audit(stage, **fields)
    except Exception:  # noqa: BLE001 — the audit trail must never break egress
        logger.debug("net pump audit skipped stage=%s", stage, exc_info=True)


_CLIENT: Optional[PumpClient] = None
_CLIENT_LOCK = threading.Lock()


def pump() -> PumpClient:
    """This process's pump client (its pump starts on the first hand-off)."""
    global _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is None:
            _CLIENT = PumpClient()
            atexit.register(shutdown_pump)
        return _CLIENT


def current_pump() -> Optional[PumpClient]:
    """The pump client, or ``None`` when nothing was handed off in this process."""
    return _CLIENT


def shutdown_pump() -> None:
    """Close every carried connection and end the pump (idempotent; server shutdown)."""
    client = _CLIENT
    if client is not None:
        try:
            client.stop()
        except Exception:  # noqa: BLE001 — teardown must never raise into shutdown
            logger.debug("net pump stop raised during shutdown", exc_info=True)


__all__ = [
    "KIND_SPLICE",
    "KIND_TUNNEL",
    "KIND_UDP",
    "MAX_DECIDING",
    "MAX_DESTINATIONS",
    "MAX_HELD",
    "REASON_CLOSED_LOCALLY",
    "REASON_ENDED",
    "REASON_GRACE_EXPIRED",
    "REASON_PUMP_EXITED",
    "REASON_PUMP_IN_PROCESS",
    "REASON_PUMP_SPAWN_FAILED",
    "REASON_PUMP_STOPPED",
    "REASON_PUMP_UNRESPONSIVE",
    "TUNNEL_GRACE_S",
    "Engine",
    "MessageReader",
    "PumpClient",
    "current_pump",
    "main",
    "pump",
    "send_message",
    "shutdown_pump",
]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
