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
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
from typing import TYPE_CHECKING, Any, Optional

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
        #: ``(host, port)`` → the sockaddr to send to, or ``None`` when refused/unresolvable.
        self._destinations: dict[tuple[str, int], Optional[tuple]] = {}
        self._peers: set[str] = set()
        self._peers_lock = threading.Lock()
        self._recorded = 0
        self.sent = 0
        self.received = 0
        self.unsolicited = 0

    def run(self) -> None:
        logger.info("net udp association opened child=%s", self._child_id)
        try:
            self._outbound()
        finally:
            if self._sock is not None:
                try:
                    self._sock.close()
                except OSError:
                    pass
            if self._inbound_thread is not None:
                self._inbound_thread.join(timeout=1.0)
            logger.info(
                "net udp association closed child=%s sent=%d received=%d dropped_unsolicited=%d",
                self._child_id,
                self.sent,
                self.received,
                self.unsolicited,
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
            sockaddr = self._decide(host, port)
            if sockaddr is None:
                continue
            sock = self._sock or self._open(sockaddr)
            if sock is None:
                return
            target = self._target(sock, sockaddr)
            if target is None:
                continue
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

    def _decide(self, host: str, port: int) -> Optional[tuple]:
        """The address to send ``host:port``'s datagrams to, deciding a new one once."""
        key = (host.lower(), port)
        if key in self._destinations:
            return self._destinations[key]
        if len(self._destinations) >= _MAX_DESTINATIONS:
            logger.warning(
                "net udp destination dropped reason=udp_destination_cap child=%s host=%s port=%d",
                self._child_id,
                host,
                port,
            )
            return None
        sockaddr = self._resolve(host, port)
        decided: Optional[tuple] = None
        if sockaddr is not None:
            ip = _plain_ip(str(sockaddr[0]))
            network = _address_network(ip)
            if self._chokepoint._gate_allows(
                self._child_id, host, port, TRANSPORT_UDP, network=network
            ):
                decided = sockaddr
                with self._peers_lock:
                    self._peers.add(ip)
                self._record(host, port, ip, network)
        self._destinations[key] = decided
        return decided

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
