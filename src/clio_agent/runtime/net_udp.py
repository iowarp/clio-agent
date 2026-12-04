"""CLIO's side of the fence's UDP route: one gated, recorded UDP socket per tunnel.

A fenced child reaches UDP the way it reaches TCP, through its proxy: it opens ``CONNECT``
:data:`~clio_agent.runtime.net_udp_client.UDP_AUTHORITY` (see :mod:`net_udp_client` for the
wire format), and :class:`~clio_agent.runtime.net_chokepoint.Chokepoint` hands the tunnel to
:func:`serve_udp_association` instead of dialing. The child's own channel attributes it, on
the shared or per-child listener, directly or inside the Linux fence's relay tunnel.

Each tunnel gets ONE UDP socket, so every destination sees the same source address and port
(a STUN lookup reports what a peer will see, and a hole punch can reuse it). Each new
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
    try:
        sock = _bind_socket()
    except OSError as exc:
        logger.warning(
            "net udp association refused reason=udp_bind_failed child=%s error=%r", child_id, exc
        )
        client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
        return
    association = _Association(chokepoint, client, sock, child_id)
    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
    client.settimeout(None)
    chokepoint._track(client)
    association.run()


def _bind_socket() -> socket.socket:
    """One UDP socket for IPv4 and IPv6 destinations (IPv4 only where IPv6 is off)."""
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

    def __init__(
        self, chokepoint: "Chokepoint", client: socket.socket, sock: socket.socket, child_id: str
    ) -> None:
        self._chokepoint = chokepoint
        self._client = client
        self._sock = sock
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
        local = self._sock.getsockname()
        logger.info("net udp association opened child=%s local_port=%d", self._child_id, local[1])
        inbound = threading.Thread(target=self._inbound, name="clio-net-udp-in", daemon=True)
        inbound.start()
        try:
            self._outbound()
        finally:
            try:
                self._sock.close()
            except OSError:
                pass
            inbound.join(timeout=1.0)
            logger.info(
                "net udp association closed child=%s sent=%d received=%d dropped_unsolicited=%d",
                self._child_id,
                self.sent,
                self.received,
                self.unsolicited,
            )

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
            try:
                self._sock.sendto(payload, sockaddr)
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
        """The first address of ``host`` this socket can send to (``None`` when none)."""
        try:
            infos = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_DGRAM)
        except OSError as exc:
            logger.info(
                "net udp destination unresolved reason=udp_unresolved host=%s error=%r", host, exc
            )
            return None
        for family, _kind, _proto, _name, sockaddr in infos:
            if family == self._sock.family:
                return sockaddr
            if family == socket.AF_INET and self._sock.family == socket.AF_INET6:
                return (f"::ffff:{sockaddr[0]}", port, 0, 0)
        logger.info("net udp destination unreachable reason=udp_family host=%s", host)
        return None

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

    def _inbound(self) -> None:
        while True:
            try:
                payload, sender = self._sock.recvfrom(_MAX_DATAGRAM)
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
