"""The clio-owned network chokepoint — loopback CONNECT/HTTP passthrough + egress record (B4).

Owner decision #974.3/#974.7: every confined child's egress routes through ONE clio-owned
proxy, whose port is written into the srt config's ``network.httpProxyPort``. On the srt
tier the OS fence FORCES children through it (srt sets ``HTTP_PROXY``/``HTTPS_PROXY`` in the
child env AND the fence blocks direct sockets), so the proxy is enforcement, not just
cooperation; on the Landlock/floor tier the env proxy is COOPERATIVE (raw sockets bypass) —
each record says which, per-edge, never a false completeness claim.

**Transparent passthrough (B2)** — the proxy forwards BOTH proxied verbs a fenced client
emits: ``CONNECT host:port`` (the tunnel an HTTPS client opens — dial, ``200``, pump opaque
TLS, domain-level, no MITM/CA) AND absolute-form ``GET http://host/path`` (what a client
sends for a plain-HTTP target — a scientific MCP server's data source can be plain HTTP, e.g.
an NDP catalog on ``:8003``). A CONNECT-only proxy answered plain HTTP ``501`` and silently
broke every plain-HTTP fleet call under the fence — the B2 live gate caught it (#1019).

**Egress recording (B4)** — each forwarded connection (BOTH verbs) mints ONE ``net.egress``
semantic event ``{host, port, resolved_ip, child_id, mechanism, transport, at}`` via a
registered recorder (:func:`set_egress_recorder`, wired from the gact lifespan so this module
never imports the god app). Recording happens at connection OPEN — after the upstream dial,
before the bytes flow — so a failed emit is a typed log that never breaks egress.
``net.egress`` is durable-only, trace-only substrate (see
``gact.semantic_events.SSE_TRACE_ONLY_EVENT_TYPES``); the ``used web:domain@time`` ingest
edge is JOINED from it in the artifacts package.

**Byte pump.** This process parses, gates, dials and records each connection; then it hands
the open client/upstream pair to the byte pump (:mod:`net_pump`), a process of its own that
copies the bytes, so a busy server never stalls a live tunnel. The pump reports a transport
error and each tunnel's end back here, where they are logged as before.

**Per-child attribution (B4, owner decision #974 spike, srt source-verified).** srt, given an
external ``network.httpProxyPort`` (an int), sets the child's proxy env to
``http://localhost:<port>`` with **NO** credential — srt EXPLICITLY refuses to embed its
``proxyAuthToken`` for an external proxy ("embedding our token in its URL would be wrong",
``sandbox-manager.js``: ``proxyAuthToken = httpProxyPort !== undefined ? undefined : …``). A
per-child CREDENTIAL TOKEN therefore cannot survive srt's composition; a **per-child PORT**
does — each confined child gets its OWN loopback listener (:func:`Chokepoint.open_child_channel`),
that port is the child's ``httpProxyPort`` (srt tier: reached via srt's socat bridge) and the
child's ``HTTP(S)_PROXY`` env (floor/Landlock tier), so the listener a connection ARRIVES on
deterministically names the child. No timing heuristic.

**A secret per child.** The channels are on loopback, which fenced children may share (macOS,
Windows' MXC, Linux's Landlock rung). So each channel takes only requests that carry its own
secret, as the user and password of the proxy URL its child is given (:func:`channel_url`);
Codex's proxy sends it on. Without it a request is answered ``407``, so one child cannot use
what another may reach. Codex's proxy leaves it off a plain HTTP request (it sends it with
``CONNECT``), so that is taken without one where the child has a network of its own (Linux):
there no fenced program reaches another's port at all.

**Relay tunnel (Linux fence).** Codex's managed proxy forwards only public hosts upstream, so
a fenced child's CONNECT helper (:mod:`net_connect`) reaches private, link-local and loopback
hosts by first opening ``CONNECT [2001:db8::c110]:443``. That documentation address leads
nowhere else; this proxy answers it itself, reads the real ``CONNECT`` inside the tunnel,
resolves the host once and dials the addresses it classified. A non-public target carries its
``network`` kind to the gate, which asks the person unless a workspace host policy decides,
and is refused when no gate is wired. A relayed connection that lands on a port this process
listens on (CLIO's own server or proxy) is refused.

**GitHub.** A child that may use a GitHub account reaches it through
``CONNECT [2001:db8::c112]:443``, which :mod:`github_forward` answers: it adds the sign-in the
child does not have, and puts every host to the same gate (:meth:`Chokepoint.reach`).

NO SILENT FALLBACK: a bind/listen failure raises a typed :class:`ChokepointStartError`
(``chokepoint_start_failed``); the ladder degrades the RUNG (srt → landlock/floor) rather
than starting srt children that would silently lose all network. Threads are daemon +
explicitly joined on :func:`shutdown_chokepoint` (wired to the server lifespan) with an
``atexit`` backstop, so neither the proxy nor its byte pump outlives the server.
"""

from __future__ import annotations

import atexit
import base64
import hmac
import logging
import secrets
import select
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from clio_agent.runtime import github_forward as _github_forward
from clio_agent.runtime import net_pump as _net_pump
from clio_agent.runtime import net_refusals as _refusals
from clio_agent.runtime.net_child_hosts import (  # re-exported for callers
    _child_host_allowed,
    named_by_child,
    release_child_hosts,
    restrict_child_hosts,
)
from clio_agent.runtime.net_targets import (
    NETWORK_LINK_LOCAL,
    NETWORK_LOOPBACK,
    NETWORK_PRIVATE,
    _dial_addresses,
    _is_relay,
    _parse_absolute_form,
    _parse_connect_target,
    _reaches_clio_listener,
    _resolve_target,
)
from clio_agent.runtime.net_udp import is_udp_association, serve_udp_association
from clio_agent.runtime.net_upstream import _dial_tunnel, _upstream_proxy

_refused = _refusals.refused

logger = logging.getLogger(__name__)

REASON_CHOKEPOINT_START_FAILED = "chokepoint_start_failed"
#: A request on a child's channel without that child's secret.
REASON_WRONG_SECRET = "proxy_secret_missing"
#: The user part of a child's proxy URL; the password is its secret.
_PROXY_USER = "clio"
_NEEDS_SECRET = (
    b"HTTP/1.1 407 Proxy Authentication Required\r\n"
    b'Proxy-Authenticate: Basic realm="CLIO"\r\n'
    b"Content-Length: 0\r\nConnection: close\r\n\r\n"
)

#: Net-mechanism labels stamped on each ``net.egress`` (honest per tier, owner #974.3/.7):
#: srt = OS fence forces the child through the proxy; Landlock/floor = env proxy only.
MECHANISM_PROXY_ENFORCED = "proxy-enforced"
MECHANISM_PROXY_ENFORCED_EXTERNAL = "proxy-enforced-external"
MECHANISM_ENV_COOPERATIVE = "env-cooperative"

#: Loopback host the proxy binds (never a routable interface — clio-private).
_LOOPBACK = "127.0.0.1"
#: Socket timeout on the initial CONNECT line read and the upstream dial (a stalled client
#: never wedges a thread). NOT kept for the tunnel: once both ends are up the pump waits on
#: the peers, so a slow upstream answer is relayed, never cut at this bound (#1577).
_CONNECT_READ_TIMEOUT_S = 30.0
#: Bound on live per-child channels (leak guard). A confined MCP fleet is small, so this is
#: generous. Over the cap a new child gets no channel (a typed log), so a fence that holds the
#: network keeps it offline, and — critically — NEVER by evicting a
#: live child's listener (that would refuse its next connection and break its network; a dead
#: child's channel is reclaimed by :func:`Chokepoint.close_child_channel` on reap, a B5 seam).
_MAX_CHILD_CHANNELS = 128


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class EgressRecord:
    """One forwarded egress connection — the body of a ``net.egress`` semantic event.

    ``host`` is the requested authority host; ``resolved_ip`` is what the chokepoint's own
    ``getaddrinfo``/``create_connection`` resolved it to (the DNS side-channel record — the
    proxy resolves, the fenced child never issues raw UDP/53). ``child_id`` is the per-child
    channel the connection arrived on.
    ``mechanism`` is the tier's honest net enforcement (:data:`MECHANISM_PROXY_ENFORCED` vs
    :data:`MECHANISM_ENV_COOPERATIVE`). ``transport`` is ``connect`` (HTTPS tunnel),
    ``http`` (absolute-form plain HTTP) or ``udp`` (a UDP destination, see :mod:`net_udp`).

    ``method`` is the plain-HTTP request VERB (``GET``/``POST``/… uppercased), the first token
    of the absolute-form request head — the ONLY write-classification signal clio has (N2). For
    a ``CONNECT`` tunnel it is ``""`` (opaque: clio sees ``host:port`` only, never the verb), so
    an HTTPS write can never be over-claimed as write-shaped (honesty caveat, codex-net design).

    ``network`` is ``""`` for a public (or unclassified) host. For a host reached through the
    Linux fence's relay tunnel it names a non-public address the host resolved to
    (:data:`NETWORK_LOOPBACK`, :data:`NETWORK_LINK_LOCAL`, :data:`NETWORK_PRIVATE`), which the
    gate allows only with the person's approval. ``group`` is the UDP association (one ask).
    ``alive`` (gate records only) says whether the program that asked still holds its end of
    the connection, so an ask nobody waits on any more can be withdrawn.
    """

    child_id: str
    host: str
    port: int
    resolved_ip: str
    transport: str
    mechanism: str
    workspace_root: str
    at: str
    method: str = ""
    network: str = ""
    group: str = ""
    alive: Optional[Callable[[], bool]] = field(default=None, compare=False, repr=False)
    on_prompt: Optional[Callable[[], None]] = field(default=None, compare=False, repr=False)


_WAIT_NOTICE_HEADER = "x-clio-wait-notice"
_ERROR_HEADER = "X-Clio-Error"


#: The registered egress recorder (set from the gact lifespan once ARC is live). ``None``
#: before wiring (or in a plain runtime/test process) → recording is a guarded no-op.
_RECORDER: Optional[Callable[[EgressRecord], None]] = None
_RECORDER_LOCK = threading.Lock()

#: The registered deny-mode egress GATE (B5 #979.5), consulted at CONNECT before the upstream
#: dial. ``None`` (default, or a plain runtime/test process) → allow-all passthrough (the B4
#: default is ALLOW + RECORD). Wired from the gact lifespan to a closure that consults the
#: workspace's opt-in deny mode + ``host_pattern`` policies and, on an unknown domain, opens
#: the interactive permission gate. Returns ``"allow"``/``"deny"``; anything else = allow (the
#: gate must never fail CLOSED on a wiring bug — deny mode is opt-in and gated separately).
_GATE: Optional[Callable[[EgressRecord], str]] = None
_GATE_LOCK = threading.Lock()


def set_egress_recorder(recorder: Optional[Callable[[EgressRecord], None]]) -> None:
    """Register (or clear with ``None``) the process egress recorder.

    Wired from the gact lifespan (after ARC is live) to a closure that appends to the
    per-app egress ledger AND emits ``net.egress`` via ``_emit_semantic_event`` — so this
    module never imports the god app. A recorder that raises is caught at the call site (a
    failed record must never wedge the pump nor break egress).
    """
    global _RECORDER
    with _RECORDER_LOCK:
        _RECORDER = recorder


def set_egress_gate(gate: Optional[Callable[[EgressRecord], str]]) -> None:
    """Register (or clear with ``None``) the deny-mode CONNECT gate (B5 #979.5).

    Wired from the gact lifespan to a closure over ``app`` (so this module never imports the
    god app). Consulted at connection OPEN, before the upstream dial: a workspace NOT in deny
    mode returns ``"allow"`` (the B4 default), so wiring the gate is inert until a workspace
    opts in. A gate that raises is treated as allow (fail-open on a wiring bug — the deny
    decision itself is the only thing that blocks), except for a relayed private, link-local
    or loopback target, which is refused.
    """
    global _GATE
    with _GATE_LOCK:
        _GATE = gate


def clear_egress_hooks(
    gate: Optional[Callable[[EgressRecord], str]],
    recorder: Optional[Callable[[EgressRecord], None]],
) -> None:
    """Clear the gate/recorder only while they are still the given ones (app shutdown).

    A server that stops must not leave a closure over its closed stores consulting later
    egress, yet must not clear hooks a newer app in the same process has since installed.
    """
    global _GATE, _RECORDER
    with _GATE_LOCK:
        if gate is not None and _GATE is gate:
            _GATE = None
    with _RECORDER_LOCK:
        if recorder is not None and _RECORDER is recorder:
            _RECORDER = None


class ChokepointStartError(RuntimeError):
    """The chokepoint could not bind/listen — typed (``chokepoint_start_failed``)."""

    def __init__(self, message: str, *, reason: str = REASON_CHOKEPOINT_START_FAILED) -> None:
        super().__init__(message)
        self.reason = reason


class EgressRefused(PermissionError):
    """The network policy, or the person it asked, does not let a child reach a host."""


@dataclass
class _Channel:
    """A per-child loopback listener + its attribution metadata."""

    child_id: str
    listener: socket.socket
    port: int
    thread: threading.Thread
    mechanism: str
    workspace_root: str
    secret: str = field(repr=False)
    own_network: bool = False


class Chokepoint:
    """A running loopback CONNECT/HTTP passthrough that RECORDS each forwarded egress (B4).

    One listener per child (:meth:`open_child_channel`), which names the producing child and
    takes only what carries that child's secret. Accept loops + per-connection pumps run on
    daemon threads; :meth:`stop` closes every listener and joins them.
    """

    def __init__(self) -> None:
        self._stopping = threading.Event()
        #: Ids of the connections this chokepoint handed to the pump and that are still open.
        self._carried: set[int] = set()
        self._carried_lock = threading.Lock()
        self._channels: dict[str, _Channel] = {}
        self._channels_lock = threading.Lock()
        #: ``(reason, detail)`` of the last channel that could not be opened; empty once one was.
        self.failure: tuple[str, str] | None = None

    @staticmethod
    def _bind_listener() -> socket.socket:
        """Bind + listen a fresh loopback listener on an ephemeral port. Typed failure."""
        try:
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((_LOOPBACK, 0))
            listener.listen(128)
        except OSError as exc:
            raise ChokepointStartError(f"chokepoint bind/listen failed: {exc}") from exc
        return listener

    # --- per-child channels (deterministic attribution, B4) ------------------ #
    def open_child_channel(
        self,
        child_id: str,
        *,
        mechanism: str = "",
        workspace_root: str = "",
        own_network: bool = False,
    ) -> int:
        """Open (idempotent) a per-child listener and return its loopback port.

        The port is the child's ``httpProxyPort`` (srt tier) / ``HTTP(S)_PROXY`` (floor tier);
        every connection accepted on it is recorded with THIS ``child_id`` (deterministic, no
        timing heuristic). Idempotent per ``child_id`` (a re-open refreshes metadata, reuses
        the port). Bounded by :data:`_MAX_CHILD_CHANNELS`: over the cap the caller gets ``0``
        with a typed log, never by evicting a live child's listener (which would break its
        network; a dead child's channel is reclaimed by :meth:`close_child_channel` on reap).
        """
        with self._channels_lock:
            existing = self._channels.get(child_id)
            if existing is not None:
                existing.mechanism = mechanism or existing.mechanism
                existing.workspace_root = workspace_root or existing.workspace_root
                return existing.port
            if len(self._channels) >= _MAX_CHILD_CHANNELS:
                logger.warning(
                    "net chokepoint child channel refused reason=channel_cap_reached child=%s",
                    child_id,
                )
                self.failure = ("channel_cap_reached", f"{len(self._channels)} are open")
                return 0
            try:
                listener = self._bind_listener()
            except ChokepointStartError as exc:
                logger.warning(
                    "net chokepoint child channel bind failed reason=%s child=%s error=%r",
                    exc.reason,
                    child_id,
                    exc,
                )
                self.failure = (exc.reason, str(exc))
                return 0
            self.failure = None
            port = int(listener.getsockname()[1])
            thread = threading.Thread(
                target=self._accept_loop,
                args=(listener, child_id),
                name=f"clio-net-chokepoint-{child_id[:16]}",
                daemon=True,
            )
            self._channels[child_id] = _Channel(
                child_id=child_id,
                listener=listener,
                port=port,
                thread=thread,
                mechanism=mechanism,
                workspace_root=workspace_root,
                secret=secrets.token_urlsafe(24),
                own_network=own_network,
            )
            thread.start()
            return port

    def channel_secret(self, child_id: str) -> str:
        """What a request on ``child_id``'s channel has to carry (``""`` without a channel)."""
        with self._channels_lock:
            channel = self._channels.get(child_id)
        return channel.secret if channel is not None else ""

    def _authorized(self, child_id: str, head: bytes) -> bool:
        scheme, _, given = _header_value(head, "proxy-authorization").partition(" ")
        with self._channels_lock:
            channel = self._channels.get(child_id)
        if channel is not None and channel.own_network and not scheme:
            return not head.upper().startswith(b"CONNECT ")
        secret = channel.secret if channel is not None else ""
        if not secret or scheme.lower() != "basic":
            return False
        expected = base64.b64encode(f"{_PROXY_USER}:{secret}".encode()).decode()
        return hmac.compare_digest(given.strip().encode("latin-1"), expected.encode())

    def close_child_channel(self, child_id: str) -> None:
        """Close + drop a per-child channel (idempotent; called when the child is reaped)."""
        with self._channels_lock:
            channel = self._channels.pop(child_id, None)
        _refusals.forget(child_id)
        if channel is not None:
            _close_listener(channel.listener)
            channel.thread.join(timeout=1.0)

    def _accept_loop(self, listener: socket.socket, child_id: str) -> None:
        while not self._stopping.is_set():
            try:
                client, _addr = listener.accept()
            except OSError:
                break  # listener closed by stop()/close_child_channel()
            threading.Thread(
                target=self._handle,
                args=(client, child_id),
                name="clio-net-chokepoint-conn",
                daemon=True,
            ).start()

    def _handle(self, client: socket.socket, child_id: str = "") -> None:
        """Serve one client: CONNECT tunnel (HTTPS) OR absolute-form HTTP forward. Guarded.

        The passthrough must be TRANSPARENT to the fleet — a scientific MCP server may talk
        to a plain-HTTP data source (e.g. an NDP catalog on ``:8003``), which a proxied
        client sends as an absolute-form ``GET http://host/path`` line, NOT a ``CONNECT``.
        Both verbs forward here and each is RECORDED as ``net.egress`` at connection OPEN
        (off the pump), attributed to ``child_id``.
        """
        upstream: Optional[socket.socket] = None
        dial_target: Optional[tuple[str, int]] = None
        try:
            client.settimeout(_CONNECT_READ_TIMEOUT_S)
            header = self._read_request_head(client)
            if not self._authorized(child_id, header):
                logger.warning(
                    "net egress refused reason=%s child=%s", REASON_WRONG_SECRET, child_id
                )
                client.sendall(_NEEDS_SECRET)
                return
            header = _without_proxy_header(header)
            target = _parse_connect_target(header)
            relayed = target is not None and _is_relay(target)
            # A child that shares this computer's loopback (Windows MXC, macOS, Landlock) reaches
            # this channel directly, so its target is classified here like a relayed one: a
            # private host asks, or passes on a rule, instead of riding along as an ordinary domain.
            classified = relayed or (
                target is not None
                and self._channel_attribution(child_id)[0] == MECHANISM_PROXY_ENFORCED_EXTERNAL
            )
            if relayed:
                # The Linux fence's proxy passes only public hosts on, so the child's helper
                # tunnels to the relay sentinel and sends the real CONNECT inside that tunnel.
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                header = self._read_request_head(client)
                target = _parse_connect_target(header)
                if target is None or _is_relay(target):
                    client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                    return
            wants_wait_notice = _header_value(header, _WAIT_NOTICE_HEADER) == "1"
            if target is not None and _github_forward.is_github(target):
                _github_forward.serve(self, client, child_id)  # each host gated in reach()
                return
            if target is not None and is_udp_association(target):
                serve_udp_association(self, client, child_id)  # gated + recorded per datagram peer
                return
            if target is not None:
                # HTTPS: open the tunnel, then pump opaque TLS bytes (domain-level only).
                host, port = target
                dial_target = target
                prompt_sent = False

                def _notify_prompt() -> None:
                    nonlocal prompt_sent
                    if not prompt_sent:
                        prompt_sent = True
                        _send_wait_notice(client, "approval")

                def _notify_dialing() -> None:
                    if prompt_sent:
                        _send_wait_notice(client, "dialing")

                try:
                    upstream = self.reach(
                        child_id,
                        host,
                        port,
                        alive=_peer_alive(client),
                        classified=classified,
                        on_prompt=_notify_prompt if wants_wait_notice else None,
                        dialing=_notify_dialing,
                    )
                except EgressRefused:
                    client.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                    return
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                client.settimeout(None)
                self._carry_tunnel(client, upstream, host)
                return
            forward = _parse_absolute_form(header)
            if forward is None:
                client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                return
            # Plain HTTP: dial the origin, replay the head rewritten to origin-form, pump.
            # The request VERB (``method``) is visible here (unlike CONNECT) — the write-gate's
            # only honest classification signal — so it is threaded into BOTH gate + record.
            host, port, origin_head, method = forward
            dial_target = (host, port)
            if not self._gate_allows(
                child_id, host, port, "http", method, alive=_peer_alive(client)
            ):
                client.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                return
            relay = _upstream_proxy(host, "http")
            if relay is not None:
                # Behind a site proxy the origin is unreachable directly: hand the proxy the
                # request in its original absolute form.
                upstream = socket.create_connection(relay, timeout=_CONNECT_READ_TIMEOUT_S)
                origin_head = header
            else:
                upstream = socket.create_connection((host, port), timeout=_CONNECT_READ_TIMEOUT_S)
            if self._landed_on_clio(upstream, child_id, host, port):
                client.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                return
            upstream.settimeout(None)  # the dial is bounded; the tunnel waits on the peers
            self._record_open(child_id, host, port, upstream, "http", method)
            upstream.sendall(origin_head)
            client.settimeout(None)
            self._carry_tunnel(client, upstream, host)
        except (OSError, ValueError) as exc:
            detail = (
                _format_dial_error(dial_target[0], dial_target[1], exc)
                if dial_target is not None
                else ""
            )
            _send_bad_gateway(client, detail)
        finally:
            # Once carried, these are this thread's copies; the pump holds the connection.
            _safe_close(client)
            if upstream is not None:
                _safe_close(upstream)

    @staticmethod
    def _landed_on_clio(upstream: socket.socket, child_id: str, host: str, port: int) -> bool:
        """Whether a connection reached CLIO's own server or proxy: refused, and recorded so."""
        if not _reaches_clio_listener(upstream):
            return False
        logger.warning(
            "net egress refused reason=egress_target_is_clio child=%s host=%s port=%d",
            *(child_id, host, port),
        )
        _refusals.record(child_id, host, port, _refusals.TARGET_IS_CLIO)
        return True

    def reach(
        self,
        child_id: str,
        host: str,
        port: int,
        *,
        alive: Callable[[], bool],
        classified: Optional[bool] = None,
        on_prompt: Optional[Callable[[], None]] = None,
        dialing: Optional[Callable[[], None]] = None,
    ) -> socket.socket:
        """Put a TLS host to the network policy, dial it and record it, for ``child_id``.

        ``classified`` resolves the host here and has a non-public address asked about, as for
        a relayed target; by default where the fence enforces the proxy. ``on_prompt`` is
        called when the person is asked, ``dialing`` once the host is allowed.

        Raises:
            EgressRefused: The policy or the person refused it, or it is CLIO itself.
            OSError: The host could not be reached.
        """
        if classified is None:
            classified = self._channel_attribution(child_id)[0] in (
                MECHANISM_PROXY_ENFORCED,
                MECHANISM_PROXY_ENFORCED_EXTERNAL,
            )
        addresses, network = _resolve_target(host, port) if classified else ([], "")
        # Deny-mode gate (B5 #979.5): consult BEFORE dialing so a blocked domain never opens an
        # upstream socket. Allow-all when no gate is wired (B4 default).
        if not self._gate_allows(
            child_id, host, port, "connect", network=network, alive=alive, on_prompt=on_prompt
        ):
            raise EgressRefused(host)
        if dialing is not None:
            dialing()
        if addresses and _upstream_proxy(host.strip("[]"), "https") is None:
            # Dial the addresses just classified, so a second lookup cannot swap them.
            upstream = _dial_addresses(addresses, _CONNECT_READ_TIMEOUT_S)
        else:
            upstream = _dial_tunnel(host, port, _CONNECT_READ_TIMEOUT_S)
        if self._landed_on_clio(upstream, child_id, host, port):
            upstream.close()
            raise EgressRefused(host)
        upstream.settimeout(None)  # the dial is bounded; the tunnel waits on the peers
        self._record_open(child_id, host, port, upstream, "connect", network=network)
        return upstream

    def _record_open(
        self,
        child_id: str,
        host: str,
        port: int,
        upstream: Optional[socket.socket],
        transport: str,
        method: str = "",
        *,
        network: str = "",
        resolved_ip: str = "",
    ) -> None:
        """Mint ONE ``net.egress`` record at connection OPEN — off the pump, fully guarded.

        The recording is deliberately at establishment (not per-byte): it captures every
        forwarded connection, including long-lived ones, without touching the hot byte-copy
        path. A missing recorder (plain runtime/test) or a raising recorder is a typed log
        that NEVER breaks egress (the fence must not depend on the trace being wired).
        """
        recorder = _RECORDER
        if recorder is None:
            return
        try:
            if upstream is not None and not resolved_ip:
                try:
                    resolved_ip = str(upstream.getpeername()[0])
                except OSError:
                    pass
            mechanism, workspace_root = self._channel_attribution(child_id)
            recorder(
                EgressRecord(
                    child_id=child_id,
                    host=host,
                    port=int(port),
                    resolved_ip=resolved_ip,
                    transport=transport,
                    mechanism=mechanism,
                    workspace_root=workspace_root,
                    at=_utcnow_iso(),
                    method=method,
                    network=network,
                )
            )
        except Exception as exc:  # noqa: BLE001 — a record must never wedge the pump/egress
            logger.debug(
                "net egress record skipped reason=egress_record_failed child=%s host=%s error=%r",
                child_id,
                host,
                exc,
            )

    def _gate_allows(
        self,
        child_id: str,
        host: str,
        port: int,
        transport: str,
        method: str = "",
        *,
        network: str = "",
        group: str = "",
        alive: Optional[Callable[[], bool]] = None,
        on_prompt: Optional[Callable[[], None]] = None,
    ) -> bool:
        """Consult the deny-mode / write gate for one egress (B5 #979.5, N2). ``True`` = allow.

        Builds the pre-dial :class:`EgressRecord` (``resolved_ip=""``) attributed to the child's
        channel; it may block while the person is asked. No gate wired → allow (the B4 ALLOW +
        RECORD default). The wired gate (``grants._egress_gate_decision``) fails CLOSED with a
        typed reason in deny mode; this residual ``except`` only covers a gate that crashes
        entirely (treated as unwired, so egress is not severed). A non-public target
        (``network`` set) is refused in both cases instead.
        """
        if not _child_host_allowed(child_id, host, port, plain=transport == "http" or port == 80):
            logger.info(
                "net egress refused reason=child_host_not_allowed child=%s host=%s", child_id, host
            )
            return _refused(child_id, host, port, _refusals.CHILD_HOST_NOT_ALLOWED)
        if network and named_by_child(child_id, host):
            network = ""  # the person said yes to exactly this host; their rules still apply
        gate = _GATE
        if gate is None:
            # Nobody can approve a private, link-local or loopback host, so it stays closed.
            return not network or _refused(child_id, host, port, _refusals.PRIVATE_ADDRESS)
        mechanism, workspace_root = self._channel_attribution(child_id)
        try:
            decision = gate(
                EgressRecord(
                    child_id=child_id,
                    host=host,
                    port=int(port),
                    resolved_ip="",
                    transport=transport,
                    mechanism=mechanism,
                    workspace_root=workspace_root,
                    at=_utcnow_iso(),
                    method=method,
                    network=network,
                    group=group,
                    alive=alive,
                    on_prompt=on_prompt,
                )
            )
        except Exception as exc:  # noqa: BLE001 — a gate wiring bug must never sever egress
            logger.debug(
                "net egress gate errored reason=egress_gate_failed host=%s network=%s error=%r",
                host,
                network,
                exc,
            )
            return not network or _refused(child_id, host, port, _refusals.PRIVATE_ADDRESS)
        if decision != "deny":
            return True
        reason = str(getattr(decision, "reason", "") or _refusals.GATE_DENY)
        return _refused(child_id, host, port, reason, str(getattr(decision, "rule", "")))

    def _channel_attribution(self, child_id: str) -> tuple[str, str]:
        """The ``(mechanism, workspace_root)`` recorded for ``child_id`` (``("","")`` if none)."""
        if not child_id:
            return "", ""
        with self._channels_lock:
            channel = self._channels.get(child_id)
            if channel is None:
                return "", ""
            return channel.mechanism, channel.workspace_root

    @staticmethod
    def _read_request_head(sock: socket.socket) -> bytes:
        """Read up to the CRLFCRLF end of the request head (bounded)."""
        data = b""
        while b"\r\n\r\n" not in data and len(data) < 16 * 1024:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        return data

    def _carry(
        self, kind: str, socks: tuple[socket.socket, ...], on_event: Callable[[dict], None], **meta
    ) -> Optional[int]:
        """Hand ``socks`` to the byte pump (:mod:`net_pump`); the connection's id, or ``None``.

        ``on_event`` gets the pump's reports for it, ending with ``closed``. ``None`` means the
        chokepoint is stopping and ``socks`` stay with the caller.
        """
        if self._stopping.is_set():
            return None

        def _event(report: dict) -> None:
            if report.get("op") == "closed":
                with self._carried_lock:
                    self._carried.discard(int(report.get("id", 0)))
            on_event(report)

        conn_id = _net_pump.pump().hand_off(kind, socks, _event, **meta)
        if conn_id is None:
            return None
        with self._carried_lock:
            self._carried.add(conn_id)
        if not _net_pump.pump().carries(conn_id):
            with self._carried_lock:
                self._carried.discard(conn_id)  # it ended before it was noted
        elif self._stopping.is_set():
            _net_pump.pump().close(conn_id)
        return conn_id

    def _carry_tunnel(self, client: socket.socket, upstream: socket.socket, host: str) -> None:
        """Hand an open tunnel to the pump, which copies its bytes from here on."""
        if (
            self._carry(
                _net_pump.KIND_TUNNEL,
                (client, upstream),
                lambda report: _tunnel_event(host, report),
                host=host,
            )
            is None
        ):
            logger.warning(
                "net tunnel closed reason=%s host=%s (the byte pump did not take it)",
                _net_pump.REASON_PUMP_STOPPED,
                host,
            )

    def stop(self) -> None:
        """Close every listener + all live tunnels and join the accept loops (idempotent)."""
        self._stopping.set()
        with self._channels_lock:
            channels = list(self._channels.values())
            self._channels.clear()
        for channel in channels:
            _close_listener(channel.listener)
        with self._carried_lock:
            carried = list(self._carried)
        client = _net_pump.current_pump()
        if client is not None:
            for conn_id in carried:
                client.close(conn_id)
        for channel in channels:
            channel.thread.join(timeout=1.0)


def _tunnel_event(host: str, report: dict) -> None:
    """Log what the pump reports about one tunnel: a transport error, or how it ended.

    A transport error cutting a tunnel mid-flight is a WARNING with a typed reason, so a
    truncated response is never silent. When the upstream has finished and the client is
    still sending after the grace, the tunnel is closed and that is logged.
    """
    op = report.get("op")
    if op == "cut":
        logger.warning(
            "net tunnel cut reason=tunnel_transport_error direction=%s host=%s error=%s",
            report.get("direction", ""),
            host,
            report.get("error", ""),
        )
    elif op == "closed":
        reason = report.get("reason")
        if reason == _net_pump.REASON_GRACE_EXPIRED:
            logger.info("net tunnel closing reason=tunnel_closed_after_upstream_eof host=%s", host)
        elif reason == _net_pump.REASON_PUMP_EXITED:
            logger.warning("net tunnel cut reason=%s host=%s", reason, host)


def _close_listener(listener: socket.socket) -> None:
    """Wake an accept blocked on another thread before releasing its socket."""
    try:
        listener.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # Already closed or not connected; closing remains idempotent.
    _safe_close(listener)


def _peer_alive(client: socket.socket) -> Callable[[], bool]:
    """Whether the program still holds its end of ``client`` while its gate waits.

    The program sent its request and waits for the reply, so nothing should be readable; a
    readable socket that peeks no bytes has been closed by the program (its own connect timeout
    gave up), and a reset one is gone too. Bytes it sent early count as alive.
    """

    def alive() -> bool:
        try:
            readable, _, _ = select.select([client], [], [], 0)
            if not readable:
                return True
            return client.recv(1, socket.MSG_PEEK) != b""
        except (OSError, ValueError):
            return False

    return alive


def _header_value(head: bytes, name: str) -> str:
    """Case-insensitive header lookup on a raw HTTP request head (``""`` when absent)."""
    for raw in head.split(b"\r\n")[1:]:
        key, _sep, value = raw.decode("latin-1", "replace").partition(":")
        if key.strip().lower() == name:
            return value.strip()
    return ""


def _without_proxy_header(data: bytes) -> bytes:
    """The request without its ``Proxy-Authorization``, which is for this proxy alone."""
    head, end, rest = data.partition(b"\r\n\r\n")
    kept = [
        line for line in head.split(b"\r\n") if not line.lower().startswith(b"proxy-authorization:")
    ]
    return b"\r\n".join(kept) + end + rest


def _send_wait_notice(client: socket.socket, state: str) -> None:
    """Send an interim ``102 Processing`` head telling an opted-in shim what the proxy waits on."""
    try:
        client.sendall(f"HTTP/1.1 102 Processing\r\nX-Clio-Wait: {state}\r\n\r\n".encode("latin-1"))
    except OSError:
        pass


def _format_dial_error(host: str, port: int, exc: BaseException) -> str:
    """Human-readable reason why the chokepoint could not reach ``host:port``."""
    target = f"[{host}]:{port}" if ":" in host and not host.startswith("[") else f"{host}:{port}"
    if isinstance(exc, TimeoutError):
        reason = "connection timed out"
    elif isinstance(exc, ConnectionRefusedError):
        reason = "connection refused"
    elif isinstance(exc, OSError):
        reason = (exc.strerror or str(exc) or exc.__class__.__name__).strip()
    else:
        reason = (str(exc) or exc.__class__.__name__).strip()
    reason = " ".join(reason.splitlines()).strip()
    return f"could not reach {target}: {reason}" if reason else f"could not reach {target}"


def _send_bad_gateway(client: socket.socket, detail: str = "") -> None:
    """Reply ``502 Bad Gateway``, carrying ``detail`` in ``X-Clio-Error`` and the body."""
    clean = " ".join(detail.splitlines()).strip()
    try:
        if clean:
            body = (clean + "\n").encode("utf-8", "replace")
            header_val = clean.encode("latin-1", "replace").decode("latin-1")
            head = (
                "HTTP/1.1 502 Bad Gateway\r\n"
                f"{_ERROR_HEADER}: {header_val}\r\n"
                "Content-Type: text/plain; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n"
                "\r\n"
            ).encode("latin-1")
            client.sendall(head + body)
        else:
            client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
    except OSError:
        pass


def _safe_close(sock: socket.socket) -> None:
    try:
        sock.close()
    except OSError:
        pass


# Process-lifetime singleton (same pattern as the child reaper / sandbox state).           #
_CHOKEPOINT: Optional[Chokepoint] = None
_LOCK = threading.Lock()


def install_chokepoint() -> Chokepoint:
    """Start (once) the process chokepoint and return it.

    Idempotent: a second call returns the running instance. Registers an ``atexit`` backstop
    so a server that forgot to call :func:`shutdown_chokepoint` still tears the proxy down.
    """
    global _CHOKEPOINT
    with _LOCK:
        if _CHOKEPOINT is not None:
            return _CHOKEPOINT
        chokepoint = Chokepoint()
        _CHOKEPOINT = chokepoint
        atexit.register(shutdown_chokepoint)
        return chokepoint


def current_chokepoint() -> Optional[Chokepoint]:
    """The running chokepoint, or ``None`` when none is installed in this process."""
    return _CHOKEPOINT


def open_child_channel(
    child_id: str, *, mechanism: str = "", workspace_root: str = "", own_network: bool = False
) -> int:
    """Open a per-child egress channel on the process chokepoint (installing it if needed).

    Returns the per-child loopback port, or ``0`` when no channel could be opened (the caller
    decides, with a typed reason in the log).
    """
    return install_chokepoint().open_child_channel(
        child_id, mechanism=mechanism, workspace_root=workspace_root, own_network=own_network
    )


def channel_failure() -> tuple[str, str] | None:
    """Why the last program that needed a channel got none; ``None`` when it got one."""
    return _CHOKEPOINT.failure if _CHOKEPOINT is not None else None


def channel_credentials(child_id: str) -> tuple[str, str]:
    """The user and password a client of ``child_id``'s channel gives (empty without one)."""
    chokepoint = _CHOKEPOINT
    secret = chokepoint.channel_secret(child_id) if chokepoint is not None else ""
    return (_PROXY_USER, secret) if secret else ("", "")


def channel_url(child_id: str, port: int) -> str:
    """The proxy URL of ``child_id``'s channel on ``port``, with its secret."""
    user, secret = channel_credentials(child_id)
    return f"http://{user}:{secret}@{_LOOPBACK}:{port}"


def close_child_channel(child_id: str) -> None:
    """Close a per-child egress channel on the process chokepoint (idempotent, guarded)."""
    chokepoint = _CHOKEPOINT
    if chokepoint is not None:
        chokepoint.close_child_channel(child_id)


def shutdown_chokepoint() -> None:
    """Stop + clear the process chokepoint and end the byte pump (idempotent; wired to the
    server lifespan)."""
    global _CHOKEPOINT
    with _LOCK:
        if _CHOKEPOINT is not None:
            try:
                _CHOKEPOINT.stop()
            except Exception:  # noqa: BLE001 — teardown must never raise into shutdown
                logger.debug("net chokepoint stop raised during shutdown", exc_info=True)
            _CHOKEPOINT = None
    _net_pump.shutdown_pump()


__all__ = [
    "MECHANISM_ENV_COOPERATIVE",
    "MECHANISM_PROXY_ENFORCED",
    "NETWORK_LINK_LOCAL",
    "NETWORK_LOOPBACK",
    "NETWORK_PRIVATE",
    "REASON_CHOKEPOINT_START_FAILED",
    "Chokepoint",
    "ChokepointStartError",
    "EgressRecord",
    "EgressRefused",
    "channel_credentials",
    "channel_failure",
    "channel_url",
    "close_child_channel",
    "current_chokepoint",
    "install_chokepoint",
    "open_child_channel",
    "release_child_hosts",
    "restrict_child_hosts",
    "set_egress_gate",
    "set_egress_recorder",
    "shutdown_chokepoint",
]
