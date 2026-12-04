"""CLIO's side of the fence's UDP route: one gated, recorded UDP socket per tunnel.

A fenced child reaches UDP the way it reaches TCP, through its proxy: it opens ``CONNECT``
:data:`~clio_agent.runtime.net_udp_client.UDP_AUTHORITY` (see :mod:`net_udp_client` for the
wire format), and :class:`~clio_agent.runtime.net_chokepoint.Chokepoint` hands the tunnel to
:func:`serve_udp_association` instead of dialing. The child's own channel attributes it, on
the shared or per-child listener, directly or inside the Linux fence's relay tunnel.

Each tunnel gets ONE UDP socket, so every destination sees the same source address and port
(a STUN lookup reports what a peer will see, and a hole punch can reuse it). The socket is
bound at the tunnel's first allowed destination to the source address the routing table picks
toward it: on a split-route host (a VPN beside Wi-Fi) a wildcard socket would leave from a
different address per destination, so the mapping STUN learned would not be the one a punch
uses. Toward loopback, or when no route source can be found, it keeps the wildcard. Each new
destination is decided by the same egress gate as a TCP ``CONNECT`` (host policies, deny mode,
the person's approval; a private, link-local or loopback address always needs consent) and
recorded once as ``net.egress`` with ``transport="udp"``. Only datagrams from an address the
tunnel has sent to are delivered back, so the socket answers nobody the child did not reach.

A destination is decided on its own thread, so one awaiting the person never holds up the
others: a hole punch sends to private candidates and a public one at once, and the public one
must leave (and its reply come back) while the person is asked about the rest. Until its
decision a destination keeps its newest few datagrams and drops older ones (UDP is lossy); once
allowed they are sent, once refused they are dropped. The tunnel's destinations waiting at the
same time share one ask (``EgressRecord.group``, see ``gact.runtime.egress_group``).
"""

from __future__ import annotations

import collections
import ipaddress
import logging
import socket
import threading
import uuid
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Optional

from clio_agent.runtime import egress_origin
from clio_agent.runtime.net_targets import _address_network
from clio_agent.runtime.net_udp_client import (
    UDP_HOST,
    UDP_PORT,
    decode_datagram,
    encode_datagram,
    read_frame,
    write_frame,
)

if TYPE_CHECKING:
    from clio_agent.runtime.net_chokepoint import Chokepoint

logger = logging.getLogger(__name__)

TRANSPORT_UDP = "udp"
#: Distinct destinations one tunnel may reach; beyond it new ones are dropped (typed log).
_MAX_DESTINATIONS = 4096
#: Destinations recorded as ``net.egress`` per tunnel; a hole punch that sprays many ports of
#: one peer is gated per port but recorded up to this count, then logged once.
_MAX_RECORDS = 64
_MAX_DATAGRAM = 65535
#: Datagrams one destination keeps while its decision is pending (the newest; older ones drop).
_MAX_HELD = 4
#: Destinations one tunnel may have awaiting a decision at once; beyond it a new destination's
#: datagram is dropped (typed log) and the destination is decided when it is sent to again.
_MAX_DECIDING = 256


def is_udp_association(target: tuple[str, int]) -> bool:
    """Whether a CONNECT target is the UDP tunnel sentinel (see :mod:`net_udp_client`)."""
    host, port = target
    if port != UDP_PORT:
        return False
    try:
        return ipaddress.ip_address(host.strip("[]")) == ipaddress.ip_address(UDP_HOST)
    except ValueError:
        return False


def serve_udp_association(chokepoint: "Chokepoint", client: socket.socket, child_id: str) -> None:
    """Answer the tunnel and carry its datagrams until either side closes (blocks)."""
    association = _Association(chokepoint, client, child_id)
    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
    client.settimeout(None)
    chokepoint._track(client)
    association.run()


def _route_source(sockaddr: tuple) -> Optional[tuple]:
    """The local address the routing table sends ``sockaddr``'s datagrams from (no packet
    leaves: a UDP ``connect`` only picks the route), or ``None`` when there is none."""
    family = socket.AF_INET6 if len(sockaddr) == 4 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.connect(sockaddr)
            local = probe.getsockname()
    except OSError as exc:
        logger.info("net udp route source unknown reason=udp_no_route error=%r", exc)
        return None
    address = ipaddress.ip_address(str(local[0]).split("%", 1)[0])
    if address.is_loopback or address.is_unspecified:
        return None
    return (local[0], 0) if family == socket.AF_INET else (local[0], 0, 0, local[3])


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


def _plain_ip(address: str) -> str:
    """``address`` without an IPv4-mapped IPv6 prefix or scope."""
    try:
        parsed: Any = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    return str(parsed)


class _Association:
    """One tunnel's UDP socket, its decided destinations and the peers it may hear from."""

    def __init__(self, chokepoint: "Chokepoint", client: socket.socket, child_id: str) -> None:
        self._chokepoint = chokepoint
        self._client = client
        #: Bound at the first allowed destination (:meth:`_open`).
        self._sock: Optional[socket.socket] = None
        self._pinned = False
        self._inbound_thread: Optional[threading.Thread] = None
        self._child_id = child_id
        #: Names this tunnel to the gate, so its destinations awaiting the person share one ask.
        self._group = f"udp_{uuid.uuid4().hex[:12]}"
        #: Guards the socket, the decisions and the held datagrams; never held across the gate.
        self._lock = threading.Lock()
        self._closed = False
        #: ``(host, port)`` → the sockaddr to send to, or ``None`` when refused/unresolvable.
        self._destinations: dict[tuple[str, int], Optional[tuple]] = {}
        #: ``(host, port)`` awaiting a decision → its newest datagrams.
        self._held: dict[tuple[str, int], collections.deque[bytes]] = {}
        self._peers: set[str] = set()
        self._peers_lock = threading.Lock()
        self._recorded = 0
        self.sent = 0
        self.received = 0
        self.unsolicited = 0
        self.dropped_undecided = 0

    def run(self) -> None:
        logger.info("net udp association opened child=%s group=%s", self._child_id, self._group)
        # The calls using the channel now opened this flow: its asks go to their conversation.
        egress_origin.flow_opened(self._group, self._child_id)
        try:
            self._outbound()
        finally:
            egress_origin.flow_closed(self._group)
            with self._lock:
                self._closed = True
                sock = self._sock
                self._held.clear()
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            if self._inbound_thread is not None:
                self._inbound_thread.join(timeout=1.0)
            logger.info(
                "net udp association closed child=%s sent=%d received=%d dropped_unsolicited=%d "
                "dropped_undecided=%d",
                self._child_id,
                self.sent,
                self.received,
                self.unsolicited,
                self.dropped_undecided,
            )

    def _open(self, sockaddr: tuple) -> Optional[socket.socket]:
        """The tunnel's socket, bound to the route source toward its first ``sockaddr``."""
        source = _route_source(sockaddr)
        try:
            try:
                sock = _bind_socket(source)
                self._pinned = source is not None
            except OSError as exc:
                if source is None:
                    raise
                logger.warning(
                    "net udp source not pinned reason=udp_source_bind_failed child=%s "
                    "source=%s error=%r",
                    self._child_id,
                    source[0],
                    exc,
                )
                sock = _bind_socket()
        except OSError as exc:
            logger.warning(
                "net udp association closed reason=udp_bind_failed child=%s error=%r",
                self._child_id,
                exc,
            )
            return None
        self._sock = sock
        local = sock.getsockname()
        logger.info(
            "net udp association bound child=%s local=%s:%d pinned=%s",
            self._child_id,
            local[0],
            local[1],
            self._pinned,
        )
        self._inbound_thread = threading.Thread(
            target=self._inbound, args=(sock,), name="clio-net-udp-in", daemon=True
        )
        self._inbound_thread.start()
        return sock

    def _outbound(self) -> None:
        while True:
            try:
                datagram = read_frame(self._client)
            except OSError:
                return
            if datagram is None:
                return
            try:
                host, port, payload = decode_datagram(datagram)
            except ValueError as exc:
                logger.debug("net udp datagram dropped reason=udp_bad_datagram error=%s", exc)
                continue
            key = (host.lower(), port)
            with self._lock:
                if key not in self._destinations:
                    self._hold(key, host, port, payload)
                    continue
                sockaddr, sock = self._destinations[key], self._sock
            if sockaddr is not None and sock is not None:
                self._send(sock, sockaddr, payload, host, port)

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
            logger.debug(
                "net udp send failed reason=udp_send_failed host=%s port=%d error=%r",
                host,
                port,
                exc,
            )

    def _hold(self, key: tuple[str, int], host: str, port: int, payload: bytes) -> None:
        """Keep a datagram for a destination not decided yet, starting its decision once
        (called under :attr:`_lock`; the decision runs on its own thread)."""
        held = self._held.get(key)
        if held is not None:
            if len(held) == _MAX_HELD:
                self.dropped_undecided += 1
            held.append(payload)
            return
        reason = ""
        if len(self._destinations) + len(self._held) >= _MAX_DESTINATIONS:
            reason = "udp_destination_cap"
        elif len(self._held) >= _MAX_DECIDING:
            reason = "udp_deciding_cap"
        if reason:
            self.dropped_undecided += 1
            logger.warning(
                "net udp destination dropped reason=%s child=%s host=%s port=%d",
                reason,
                self._child_id,
                host,
                port,
            )
            return
        self._held[key] = collections.deque([payload], maxlen=_MAX_HELD)
        threading.Thread(
            target=self._decide, args=(key, host, port), name="clio-net-udp-gate", daemon=True
        ).start()

    def _decide(self, key: tuple[str, int], host: str, port: int) -> None:
        """Decide one new destination (may wait for the person), then send what it kept."""
        sockaddr: Optional[tuple] = None
        allowed = sent = False
        ip = network = ""
        try:
            sockaddr = self._resolve(host, port)
            if sockaddr is not None:
                ip = _plain_ip(str(sockaddr[0]))
                network = _address_network(ip)
                allowed = self._chokepoint._gate_allows(
                    self._child_id, host, port, TRANSPORT_UDP, network=network, group=self._group
                )
        finally:
            # A gate that raised leaves the destination refused (the error itself propagates).
            with self._lock:
                held = self._held.pop(key, None) or ()
                if not self._closed:
                    sent = self._settle(key, sockaddr if allowed else None, held, ip, host, port)
        if sent:
            self._record(host, port, ip, network)

    def _settle(
        self,
        key: tuple[str, int],
        sockaddr: Optional[tuple],
        held: Iterable[bytes],
        ip: str,
        host: str,
        port: int,
    ) -> bool:
        """Store a decision and send the datagrams kept for it, before any later one (called
        under :attr:`_lock`, which :meth:`_outbound` takes before sending). ``True`` = allowed."""
        held = list(held)
        sock = self._sock
        if sockaddr is not None and sock is None:
            sock = self._open(sockaddr)
            if sock is None:
                self._destinations[key] = None
                try:
                    self._client.shutdown(socket.SHUT_RDWR)  # ends the tunnel (bind failed)
                except OSError:
                    pass
                return False
        self._destinations[key] = sockaddr
        if sockaddr is None or sock is None:
            self.dropped_undecided += len(held)
            return False
        with self._peers_lock:
            self._peers.add(ip)
        for payload in held:
            self._send(sock, sockaddr, payload, host, port)
        return True

    def _resolve(self, host: str, port: int) -> Optional[tuple]:
        """The first address of ``host`` the tunnel's socket can send to (``None`` when none);
        before the socket is bound, the first address of either family."""
        try:
            infos = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_DGRAM)
        except OSError as exc:
            logger.info(
                "net udp destination unresolved reason=udp_unresolved host=%s error=%r", host, exc
            )
            return None
        sock = self._sock
        for family, _kind, _proto, _name, sockaddr in infos:
            if family not in (socket.AF_INET, socket.AF_INET6):
                continue
            if sock is None or family == sock.family:
                return sockaddr
            if family == socket.AF_INET and sock.family == socket.AF_INET6 and not self._pinned:
                return sockaddr
        logger.info("net udp destination unreachable reason=udp_family host=%s", host)
        return None

    def _target(self, sock: socket.socket, sockaddr: tuple) -> Optional[tuple]:
        """``sockaddr`` as ``sock`` sends to it (IPv4 is mapped on a dual-stack socket)."""
        if len(sockaddr) == 2 and sock.family == socket.AF_INET6:
            return (f"::ffff:{sockaddr[0]}", sockaddr[1], 0, 0)
        if len(sockaddr) == 4 and sock.family == socket.AF_INET:
            logger.info("net udp destination unreachable reason=udp_family host=%s", sockaddr[0])
            return None
        return sockaddr

    def _record(self, host: str, port: int, ip: str, network: str) -> None:
        if self._recorded >= _MAX_RECORDS:
            if self._recorded == _MAX_RECORDS:
                logger.info(
                    "net udp records capped reason=udp_record_cap child=%s count=%d",
                    self._child_id,
                    _MAX_RECORDS,
                )
                self._recorded += 1
            return
        self._recorded += 1
        self._chokepoint._record_open(
            self._child_id, host, port, None, TRANSPORT_UDP, network=network, resolved_ip=ip
        )

    def _inbound(self, sock: socket.socket) -> None:
        while True:
            try:
                payload, sender = sock.recvfrom(_MAX_DATAGRAM)
            except ConnectionResetError:
                continue  # Windows: an earlier datagram's ICMP port-unreachable, not a close
            except OSError:
                break
            ip = _plain_ip(str(sender[0]))
            with self._peers_lock:
                known = ip in self._peers
            if not known:
                self.unsolicited += 1
                continue
            try:
                write_frame(self._client, encode_datagram(ip, int(sender[1]), payload))
                self.received += 1
            except (OSError, ValueError):
                break
        try:
            self._client.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


__all__ = ["TRANSPORT_UDP", "is_udp_association", "serve_udp_association"]
