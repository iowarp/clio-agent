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

The socket and the datagrams live in the byte pump (:mod:`net_pump`), a process of its own,
so a busy server never delays them. The pump asks this side about each new destination; the
gate, the record and the answer stay here, and an allowed destination is then carried without
asking again.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
import uuid
from typing import TYPE_CHECKING, Optional

from clio_agent.runtime import egress_origin
from clio_agent.runtime import net_pump as _net_pump
from clio_agent.runtime.net_targets import _address_network
from clio_agent.runtime.net_udp_client import UDP_HOST, UDP_PORT, _plain_ip

if TYPE_CHECKING:
    from clio_agent.runtime.net_chokepoint import Chokepoint

logger = logging.getLogger(__name__)

TRANSPORT_UDP = "udp"
#: Destinations recorded as ``net.egress`` per tunnel; a hole punch that sprays many ports of
#: one peer is gated per port but recorded up to this count, then logged once.
_MAX_RECORDS = 64
#: How long a decision waits for the pump to bind the tunnel's socket.
_BIND_WAIT_S = 10.0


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
    """Answer the tunnel and hand it to the byte pump, which carries its datagrams (returns
    once handed over; the tunnel's decisions run on their own threads)."""
    association = _Association(chokepoint, child_id)
    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
    client.settimeout(None)
    association.start(client)


class _Association:
    """One tunnel's decisions: the pump asks about each new destination, this side gates and
    records it and answers; the pump owns the sockets and the datagrams."""

    def __init__(self, chokepoint: "Chokepoint", child_id: str) -> None:
        self._chokepoint = chokepoint
        self._child_id = child_id
        #: Names this tunnel to the gate, so its destinations awaiting the person share one ask.
        self._group = f"udp_{uuid.uuid4().hex[:12]}"
        self._conn_id: Optional[int] = None
        self._started = threading.Event()
        #: Guards the socket's state mirrored from the pump and the record count.
        self._lock = threading.Lock()
        self._open_lock = threading.Lock()
        self._opening = False
        self._bound = threading.Event()
        self._bound_ok = False
        #: The pump's socket family and whether it is pinned to a route source, once bound.
        self._family: Optional[int] = None
        self._pinned = False
        self._closed = False
        self._recorded = 0

    def start(self, client: socket.socket) -> None:
        logger.info("net udp association opened child=%s group=%s", self._child_id, self._group)
        # The calls using the channel now opened this flow: its asks go to their conversation.
        egress_origin.flow_opened(self._group, self._child_id)
        conn_id = self._chokepoint._carry(
            _net_pump.KIND_UDP, (client,), self._event, child=self._child_id
        )
        if conn_id is None:
            logger.warning(
                "net udp association refused reason=%s child=%s (the byte pump did not take it)",
                _net_pump.REASON_PUMP_STOPPED,
                self._child_id,
            )
            self._finish({})
            self._started.set()
            return
        self._conn_id = conn_id
        self._started.set()

    def _event(self, report: dict) -> None:
        """A pump report for this tunnel (on the pump's reader thread: never blocks)."""
        op = report.get("op")
        if op == "udp_decide":
            threading.Thread(
                target=self._decide,
                args=(str(report.get("host", "")), int(report.get("port", 0))),
                name="clio-net-udp-gate",
                daemon=True,
            ).start()
        elif op == "udp_bound":
            with self._lock:
                self._bound_ok = bool(report.get("ok"))
                if self._bound_ok:
                    self._family = int(report.get("family", 0)) or None
                    self._pinned = bool(report.get("pinned"))
            if self._bound_ok:
                local = report.get("local") or ["", 0]
                logger.info(
                    "net udp association bound child=%s local=%s:%d pinned=%s",
                    self._child_id,
                    local[0],
                    int(local[1]),
                    self._pinned,
                )
            self._bound.set()
        elif op == "closed":
            self._finish(report)

    def _finish(self, report: dict) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._bound.set()
        egress_origin.flow_closed(self._group)
        if report.get("reason") == _net_pump.REASON_PUMP_EXITED:
            logger.warning(
                "net udp association cut reason=%s child=%s",
                _net_pump.REASON_PUMP_EXITED,
                self._child_id,
            )
        logger.info(
            "net udp association closed child=%s sent=%d received=%d dropped_unsolicited=%d "
            "dropped_undecided=%d",
            self._child_id,
            int(report.get("sent", 0)),
            int(report.get("received", 0)),
            int(report.get("unsolicited", 0)),
            int(report.get("dropped_undecided", 0)),
        )

    def _decide(self, host: str, port: int) -> None:
        """Decide one new destination (may wait for the person), then tell the pump."""
        self._started.wait(_BIND_WAIT_S)
        conn_id = self._conn_id
        if conn_id is None:
            return
        sockaddr: Optional[tuple] = None
        allowed = False
        ip = network = ""
        try:
            sockaddr = self._resolve(host, port)
            if sockaddr is not None:
                ip = _plain_ip(str(sockaddr[0]))
                network = _address_network(ip)
                allowed = self._chokepoint._gate_allows(
                    self._child_id, host, port, TRANSPORT_UDP, network=network, group=self._group
                )
            if allowed and sockaddr is not None and self._open(conn_id, sockaddr):
                self._record(host, port, ip, network)
        finally:
            # A gate that raised leaves the destination refused (the error itself propagates).
            _net_pump.pump().send(
                conn_id,
                {
                    "op": "udp_verdict",
                    "host": host,
                    "port": port,
                    "sockaddr": list(sockaddr) if allowed and sockaddr is not None else None,
                    "ip": ip,
                },
            )

    def _open(self, conn_id: int, sockaddr: tuple) -> bool:
        """Have the pump bind the tunnel's socket (toward its first allowed ``sockaddr``);
        ``True`` once it is bound and the tunnel is open."""
        with self._open_lock:
            if not self._opening:
                self._opening = True
                _net_pump.pump().send(conn_id, {"op": "udp_open", "sockaddr": list(sockaddr)})
        self._bound.wait(_BIND_WAIT_S)
        with self._lock:
            return self._bound_ok and not self._closed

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
        with self._lock:
            bound, pinned = self._family, self._pinned
        for family, _kind, _proto, _name, sockaddr in infos:
            if family not in (socket.AF_INET, socket.AF_INET6):
                continue
            if bound is None or family == bound:
                return sockaddr
            if family == socket.AF_INET and bound == socket.AF_INET6 and not pinned:
                return sockaddr
        logger.info("net udp destination unreachable reason=udp_family host=%s", host)
        return None

    def _record(self, host: str, port: int, ip: str, network: str) -> None:
        with self._lock:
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


__all__ = ["TRANSPORT_UDP", "is_udp_association", "serve_udp_association"]
