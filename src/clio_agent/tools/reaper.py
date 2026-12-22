"""Idle-TTL + LRU reclamation for per-workspace tool executors (#930 S3/#933).

Each distinct workspace root materializes a resident MCP fleet (executor +
lazily-spawned stdio servers). Before this module they lived until process
shutdown — a day of desktop use accumulated fleets toward OOM (#929). The
reaper closes a workspace executor once it has been IDLE for the TTL, and
enforces an LRU cap on how many stay resident, with three hard guarantees:

- **Drain-aware**: an executor with a call in flight is never closed; the
  in-flight count and idle clock live on the executor itself
  (``SyncMCPToolExecutor.busy`` / ``idle_for``).
- **Resolve-aware** (#1230): ``ClioAgent._active_tool_executor`` resolves an
  executor and returns it to the caller BEFORE the caller ever marks it busy
  (DSPy tool dispatch calls ``call_tool`` after the resolve returns, outside
  the shared registry lock) — the gap between "resolved for an imminent call"
  and "the call actually starts" is otherwise unprotected: an executor already
  idle past TTL at the moment a NEW call resolves it can be popped-and-closed
  by a reap tick landing in that gap, so the caller's very next line raises on
  a closed executor (the live defect: two ``idle_ttl`` reaps during one
  ~220s jarvis dispatch). :meth:`WorkspaceExecutorReaper.note_resolved` closes
  it: resolving a root for use counts as activity for one TTL window, exactly
  like an in-flight call or a live-turn lease.
- **Work-aware**: a fleet whose server still runs work it accepted (an MCP task, or a
  call waiting on its reply, on a connection the application kept beyond the turn) is
  in use like one with a call in flight, however long the work takes
  (:func:`~clio_agent.tools.fleet_close_listeners.fleet_held`, typed
  ``workspace_fleet_held``). Closing it would kill the process doing that work. A
  restart is the exception for accepted tasks alone: it replaces the server, and each
  task is reattached on the new one, so a relay job that runs for a day does not keep a
  pinned update from the conversation (:meth:`WorkspaceExecutorReaper._restart_waits`).
- **View-aware**: an open view whose live service the fleet's server runs (a ParaView
  front feeding the picture the person watches) holds the fleet against the idle TTL,
  the LRU cap and a restart, on screen or not, until the view closes (typed
  ``workspace_fleet_held reason=open_views`` and
  ``workspace_fleet_restart_waits_for_view``). Closing the server would end the picture.
- **Typed, never silent**: every reap emits a structured trace reason
  (``workspace_fleet_reaped reason=idle_ttl|lru_cap``) to the process
  log/trace plane. A reaped fleet is not a degradation — the next tool call
  rebuilds it lazily (#932 machinery) — but the reason is always recorded.

The registry lock is shared with the executor getter (the agent passes its
own lock) so a reap can never race a concurrent get-or-create handing out a
just-closed executor.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Callable

from clio_agent import conf
from clio_agent.runtime import trace
from clio_agent.tools.fleet_close_listeners import (
    HOLD_CALLS,
    HOLD_TASKS,
    HOLD_VIEWS,
    fleet_closed,
    fleet_hold,
    held_views,
)
from clio_agent.tools.fleet_key import fleet_root, fleet_variant, keys_at

_DEFAULT_TTL_S = 120.0
_DEFAULT_MAX_RESIDENT = 2
_TICK_S = 15.0

#: Typed outcomes of a drain-aware fleet restart request (#1033) — never silent. A resident
#: fleet child is workspace-SHARED and long-lived, so a mid-session write-root grant does not
#: reach it until it respawns; :meth:`WorkspaceExecutorReaper.request_restart` makes that true
#: at a safe boundary and reports which happened.
RESTART_RESTARTED_LIVE = "restarted_live"  # idle+unleased → closed+evicted now; rebuild is live
RESTART_DEFERRED_BUSY = "restart_deferred_busy"  # busy/leased → pending; drains at next idle pass
RESTART_NO_RESIDENT = "no_resident_child"  # nothing resident → next spawn picks up the territory


def _default_channel_closer(key: str, executor: Any) -> int:
    """Close a torn-down fleet's per-server net channels (the reap/restart stop step, #1033)."""

    from clio_agent.tools.fleet_serving import close_fleet_channels  # noqa: PLC0415

    return close_fleet_channels(key, executor)


def workspace_fleet_ttl_s() -> float:
    """The idle TTL for per-workspace fleets (config/env; #933)."""

    return float(
        conf.resolve(
            "tools.mcp.workspace_ttl_s",
            env="CLIO_MCP_WORKSPACE_TTL_S",
            default=_DEFAULT_TTL_S,
            cast=conf.as_float,
        )
    )


def workspace_fleet_max_resident() -> int:
    """The LRU cap on resident per-workspace fleets (config/env; #933)."""

    return int(
        conf.resolve(
            "tools.mcp.workspace_max_resident",
            env="CLIO_MCP_WORKSPACE_MAX_RESIDENT",
            default=_DEFAULT_MAX_RESIDENT,
            cast=conf.as_int,
        )
    )


class WorkspaceExecutorReaper:
    """Background reaper over a ``{workspace_root: executor}`` registry."""

    def __init__(
        self,
        registry: dict[str, Any],
        lock: threading.Lock,
        *,
        leases: dict[str, int] | None = None,
        ttl_s: float | None = None,
        max_resident: int | None = None,
        tick_s: float = _TICK_S,
        channel_closer: Callable[[str, Any], int] | None = None,
    ) -> None:
        self._registry = registry
        self._lock = lock
        # Turn-scoped leases (#933): a root leased by a LIVE TURN is never
        # reaped even while idle between tool calls — DSPy tools bind the
        # executor for the whole expert lifetime, so the drain unit is the
        # turn, not the individual call.
        self._leases = leases if leases is not None else {}
        # The share of ``_leases`` that only keeps a fleet resident (a conversation on
        # screen, a session waiting on its user) -- no turn runs and no tool is bound.
        # Those holds still block reaping but not a restart. Guarded by ``self._lock``.
        self.residency: dict[str, int] = {}
        # #1033: roots with a deferred fleet restart (grant landed while the
        # executor was busy/leased). The drain-aware pass in ``reap_once`` fires
        # each one at the next safe boundary — NOT a second scheduler, the same
        # idle/lease-gated loop the reaper already runs. Guarded by ``self._lock``.
        self._pending_restarts: set[str] = set()
        # #1230: monotonic timestamp of the last time a root was RESOLVED for an
        # imminent call (``note_resolved``) — the resolve-to-busy gap guard.
        # Bounded by the registry: a root is dropped here the instant it is
        # reaped/evicted (below), so this can never grow past resident roots.
        self._resolved_at: dict[str, float] = {}
        # Roots kept only because their server still runs accepted work or an open
        # live view; the typed ``workspace_fleet_held`` is emitted once each time a
        # root becomes held.
        self._held: set[str] = set()
        # Roots whose restart waits for an open live view (traced once per wait).
        self._view_waits: set[str] = set()
        # The net-channel stop step (#1033): closes a torn-down fleet's per-server
        # chokepoint listeners (reap OR restart), those no other open fleet shares.
        self._channel_closer = channel_closer or _default_channel_closer
        self._ttl_s = workspace_fleet_ttl_s() if ttl_s is None else ttl_s
        self._max_resident = (
            workspace_fleet_max_resident() if max_resident is None else max_resident
        )
        self._tick_s = tick_s
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="clio-workspace-fleet-reaper", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.ident is not None:
            self._thread.join(timeout=self._tick_s + 5)

    def _run(self) -> None:
        while not self._stop.wait(self._tick_s):
            try:
                self.reap_once()
            except Exception as exc:  # noqa: BLE001 - the reaper must never die silently
                trace.event("TOOLS", "workspace fleet reaper tick failed: reason=%s", exc)

    def reap_once(self) -> list[str]:
        """One reap pass; returns the roots reaped (test seam)."""

        to_close: list[tuple[str, Any, str]] = []
        now = time.monotonic()
        try:
            with self._lock:
                # #1033 deferred restarts FIRST: a root whose grant landed while
                # busy fires here the moment it goes idle+unleased — reason-tagged
                # ``grant_restart`` so the close+channel-close path (below) rebuilds
                # it lazily with the widened write territory. A pending root no
                # longer resident (already reaped) simply drops its flag: the next
                # spawn reads the widened territory anyway (no restart needed).
                for root in list(self._pending_restarts):
                    executor = self._registry.get(root)
                    if executor is None or getattr(executor, "closed", False):
                        self._pending_restarts.discard(root)
                        continue
                    try:
                        # A residency hold (a conversation on screen) does not keep a
                        # deferred restart waiting, nor do accepted tasks alone, as in
                        # :meth:`request_restart`.
                        busy = self._restart_waits(root, executor)
                    except Exception as exc:  # noqa: BLE001 - can't prove idle → keep deferred
                        trace.event(
                            "TOOLS",
                            "workspace_fleet_restart_probe_failed root=%s reason=%s",
                            root,
                            exc,
                        )
                        continue
                    if not busy:
                        to_close.append((root, self._registry.pop(root), "grant_restart"))
                        self._pending_restarts.discard(root)
                # Idle TTL. Leased roots (live turns) are untouchable. A
                # registry entry whose probe raises is skipped with a typed
                # reason rather than aborting the pass — an abort here would
                # orphan already-popped executors (never closed, fleet leaks).
                for root, executor in list(self._registry.items()):
                    try:
                        expired = (
                            self._leases.get(fleet_root(root), 0) == 0
                            and not self._recently_resolved(root, now)
                            and executor.idle_for() >= self._ttl_s
                            and not self._in_use(root, executor)
                        )
                    except Exception as exc:  # noqa: BLE001 - typed skip, never abort
                        trace.event(
                            "TOOLS",
                            "workspace_fleet_probe_failed root=%s reason=%s",
                            root,
                            exc,
                        )
                        continue
                    if expired:
                        to_close.append((root, self._registry.pop(root), "idle_ttl"))
                # LRU cap on the remainder (most-recently-active survive).
                if len(self._registry) > self._max_resident:
                    candidates: list[tuple[str, Any, float]] = []
                    for root, ex in self._registry.items():
                        try:
                            if (
                                self._leases.get(fleet_root(root), 0) == 0
                                and not self._recently_resolved(root, now)
                                and not self._in_use(root, ex)
                            ):
                                candidates.append((root, ex, ex.idle_for()))
                        except Exception as exc:  # noqa: BLE001 - typed skip, never abort
                            trace.event(
                                "TOOLS",
                                "workspace_fleet_probe_failed root=%s reason=%s",
                                root,
                                exc,
                            )
                    candidates.sort(key=lambda item: -item[2])
                    overflow = len(self._registry) - self._max_resident
                    for root, _executor, _idle in candidates[:overflow]:
                        to_close.append((root, self._registry.pop(root), "lru_cap"))
        finally:
            # Whatever got popped MUST be closed, even if collection blew up
            # part-way — a popped-but-unclosed executor is an invisible fleet.
            reaped: list[str] = []
            for root, executor, reason in to_close:
                # #1230: a torn-down root's resolve-activity marker goes with it —
                # never left to protect a FUTURE (unrelated) resident at this root.
                self._resolved_at.pop(root, None)
                self._held.discard(root)
                self._view_waits.discard(root)
                # CV-N2: the application's connections retained on its proxies go too.
                fleet_closed(root, executor, reason)
                try:
                    executor.close()
                except Exception as exc:  # noqa: BLE001 - close error is typed below
                    trace.event(
                        "TOOLS",
                        "workspace_fleet_reap_close_failed root=%s reason=%s",
                        root,
                        exc,
                    )
                    # The executor is already POPPED; its servers' net channels must still be
                    # closed on the error path, or their listeners leak toward
                    # _MAX_CHILD_CHANNELS. Mirrors request_restart.
                    self._close_channels(root, executor)
                    continue
                # #1033: a torn-down fleet's per-server net channels go with it (those no
                # other open fleet shares). Typed, never fatal.
                self._close_channels(root, executor)
                reaped.append(root)
                trace.event(
                    "TOOLS",
                    "workspace_fleet_reaped root=%s reason=%s resident=%d",
                    root,
                    reason,
                    len(self._registry),
                )
        return reaped

    def _in_use(self, root: str, executor: Any) -> bool:
        """Whether ``root``'s fleet has a call in flight, its server runs accepted work, or
        an open view's live service runs on it.

        MUST be called with the shared registry lock held.
        """

        if bool(getattr(executor, "busy", False)):
            return True
        hold = fleet_hold(executor)
        if hold and root not in self._held:
            reason = "open_views" if hold == HOLD_VIEWS else "accepted_work"
            trace.event("TOOLS", "workspace_fleet_held root=%s reason=%s", root, reason)
        if hold:
            self._held.add(root)
        else:
            self._held.discard(root)
        return bool(hold)

    def _restart_waits(self, root: str, executor: Any) -> bool:
        """Whether a restart of ``root``'s fleet must wait for its next idle point.

        A call in flight, a live turn, or a call waiting on its reply on a connection kept
        beyond the turn holds it. Accepted tasks alone do not: a relay job or a live view's
        forward runs for hours, and its task carries across the restart (reattached on the
        new server through its ``tasks/get``, nothing resubmitted), so a pinned update
        still reaches the conversation (typed ``workspace_fleet_restart_carries_tasks``).
        An open view's live service does not carry across, so it holds the restart until
        the view closes (typed ``workspace_fleet_restart_waits_for_view``).

        MUST be called with the shared registry lock held.
        """

        if bool(getattr(executor, "busy", False)) or self.turn_leased(root):
            return True
        hold = fleet_hold(executor)
        if hold == HOLD_TASKS:
            trace.event("TOOLS", "workspace_fleet_restart_carries_tasks root=%s", root)
        if hold == HOLD_VIEWS and root not in self._view_waits:
            self._view_waits.add(root)
            trace.event(
                "TOOLS",
                "workspace_fleet_restart_waits_for_view root=%s views=%s",
                root,
                "; ".join(held_views(executor)),
            )
        elif hold != HOLD_VIEWS:
            self._view_waits.discard(root)
        return hold in (HOLD_CALLS, HOLD_VIEWS)

    def _close_channels(self, key: str, executor: Any) -> int:
        """Close fleet ``key``'s per-server net channels (guarded, typed) — #1033.

        The channels belong to the servers, not to the folder: a server another open
        fleet routes to (MI1) keeps its channel, and every other one closes now.
        """

        try:
            return self._channel_closer(key, executor)
        except Exception as exc:  # noqa: BLE001 - a channel-close error must never abort teardown
            trace.event(
                "TOOLS",
                "workspace_fleet_channel_close_failed root=%s reason=%s",
                key,
                exc,
            )
            return 0

    def note_resolved_root(self, root: str) -> None:
        """:meth:`note_resolved` for every fleet of workspace ``root`` (lock held)."""

        for key in keys_at(list(self._registry), root) or [root]:
            self.note_resolved(key)

    def defer_restart_if_active(self, root: str, executor: Any, leases: dict[str, int]) -> bool:
        """Defer an invalidation restart when ``root``'s fleet is in live use (#1244).

        MUST be called while the caller already holds the shared registry lock
        (:meth:`note_resolved`'s contract — ``self._lock`` IS that lock and is
        not reentrant). Returns ``True`` when the fleet is busy or turn-leased:
        the restart joins the idle-pass pending set (typed reason) and the
        caller keeps serving the resident executor — a catalog invalidation
        never closes a fleet under a live turn (the executor-closed campaign
        kills). Returns ``False`` when the fleet is idle and unleased (safe to
        close inline). A residency hold alone is not live use (:func:`residency_lease`);
        an open view's live service is (:meth:`_in_use`).
        """

        try:
            held = leases.get(fleet_root(root), 0) - self.residency.get(fleet_root(root), 0)
            active = self._in_use(root, executor) or held > 0
        except Exception:  # noqa: BLE001 - can't prove idle -> never close inline
            active = True
        if not active:
            return False
        self._pending_restarts.add(root)
        trace.event(
            "TOOLS",
            "workspace_fleet_federation_evict_deferred root=%s reason=busy_or_leased",
            root,
        )
        return True

    def note_resolved(self, root: str) -> None:
        """Mark ``root`` as just resolved for an imminent call (#1230).

        MUST be called while the caller already holds the shared registry lock
        (``ClioAgent._active_tool_executor``'s ``with lock:`` block) — this does
        NOT re-acquire it (``self._lock`` is that same lock; it is not
        reentrant). Closes the resolve-to-busy gap: a resolve returns the
        executor to the caller before the caller's tool dispatch marks it busy,
        so a reap tick landing in that window would otherwise see an executor
        already idle past TTL, unleased, and not-yet-busy, and reap it out from
        under the call about to use it.
        """
        self._resolved_at[root] = time.monotonic()

    def _recently_resolved(self, root: str, now: float) -> bool:
        """True while ``root`` is still inside its post-resolve protection window."""
        resolved_at = self._resolved_at.get(root)
        return resolved_at is not None and (now - resolved_at) < self._ttl_s

    def turn_leased(self, root: str) -> bool:
        """Whether a live turn (not only a residency hold) leases ``root``.

        MUST be called with the shared registry lock held.
        """
        return self._leases.get(fleet_root(root), 0) - self.residency.get(fleet_root(root), 0) > 0

    def request_restart(self, workspace_root: str, reason: str = "grant_applied_live") -> str:
        """Request a drain-aware restart of ``workspace_root``'s resident fleet (#1033).

        The primitive behind a mid-session write-root grant taking effect on an already-spawned,
        workspace-shared fleet child. Under the SHARED registry lock (so it can never race a
        concurrent get-or-create or the reaper's pass):

        * idle + no turn lease → close the executor, close its per-child net channels, and
          evict it from the registry so the next ``_active_tool_executor`` rebuilds lazily
          with the widened ``effective_write_roots`` (returns :data:`RESTART_RESTARTED_LIVE`).
          A residency hold (:func:`residency_lease`) does not defer it: nothing is bound to
          the fleet, and the hold keeps the root resident across the rebuild. Neither do
          accepted tasks alone (a relay job, a live view's forward): they carry across the
          restart (:meth:`_restart_waits`);
        * busy, turn-leased, a call waiting on its reply on a kept connection, or an open
          view whose live service the fleet's server runs → NEVER close it under them;
          flag the root for a deferred restart that
          the reaper's idle pass drains at the next safe boundary (returns
          :data:`RESTART_DEFERRED_BUSY`);
        * nothing resident → no-op; the next spawn reads the widened territory anyway (returns
          :data:`RESTART_NO_RESIDENT`).

        The executor + channels are closed OUTSIDE the lock (a channel join can block) after an
        atomic close-and-evict under it — mirroring :meth:`reap_once`.
        """

        root = (workspace_root or "").strip()
        if not root:
            return RESTART_NO_RESIDENT
        to_close: Any = None
        with self._lock:
            executor = self._registry.get(root)
            if executor is None or getattr(executor, "closed", False):
                self._pending_restarts.discard(root)
                return RESTART_NO_RESIDENT
            try:
                busy = self._restart_waits(root, executor)
            except Exception as exc:  # noqa: BLE001 - can't prove idle → defer, never close busy
                trace.event(
                    "TOOLS",
                    "workspace_fleet_restart_probe_failed root=%s reason=%s",
                    root,
                    exc,
                )
                self._pending_restarts.add(root)
                return RESTART_DEFERRED_BUSY
            if busy:
                self._pending_restarts.add(root)
                trace.event("TOOLS", "workspace_fleet_restart_deferred root=%s reason=busy", root)
                return RESTART_DEFERRED_BUSY
            to_close = self._registry.pop(root)
            self._pending_restarts.discard(root)
            self._view_waits.discard(root)
        # As in :meth:`reap_once`: listeners let go first (an open resource watch holds the
        # client session that ``close`` waits on).
        fleet_closed(root, to_close, "restart")  # CV-N2
        try:
            to_close.close()
        except Exception as exc:  # noqa: BLE001 - close error is typed, restart still evicted
            trace.event(
                "TOOLS", "workspace_fleet_restart_close_failed root=%s reason=%s", root, exc
            )
        self._close_channels(root, to_close)
        trace.event("TOOLS", "workspace_fleet_restarted root=%s reason=%s", root, reason)
        return RESTART_RESTARTED_LIVE


def restart_every_fleet_at(agent: Any, reaper: WorkspaceExecutorReaper, root: str) -> str:
    """:meth:`WorkspaceExecutorReaper.request_restart` for every fleet of ``root`` (CV-D3).

    A workspace root restarts its plain fleet and each conversation-values fleet; a
    fleet key restarts that fleet. The outcome is deferred when any fleet deferred,
    restarted when any restarted, and no resident otherwise.
    """

    lock, executors, _leases = agent._workspace_state()
    with lock:
        keys = [root] if fleet_variant(root) else (keys_at(list(executors), root) or [root])
    outcomes = {reaper.request_restart(key) for key in keys}
    for outcome in (RESTART_DEFERRED_BUSY, RESTART_RESTARTED_LIVE):
        if outcome in outcomes:
            return outcome
    return RESTART_NO_RESIDENT


@contextmanager
def residency_lease(agent: Any, root: str, *, wait: bool = False) -> Iterator[None]:
    """Keep ``root``'s fleet resident without counting as a live turn.

    Takes the agent's ordinary fleet lease (so the reaper keeps the fleet) and records
    the hold as residency under the same lock acquisition, so a data-access change or
    a write-root grant never observes a spurious turn lease and can still restart that
    idle fleet. Without a reaper the hold stays a plain lease (typed trace): it then
    blocks those changes, the conservative side.
    """
    from clio_agent.runtime.source_policy_wait import await_source_policy_settled  # noqa: PLC0415
    from clio_agent.tools.workspace_root import canonical_workspace_root  # noqa: PLC0415

    key = canonical_workspace_root(root)
    target = fleet_root(key)
    reaper = getattr(agent, "_workspace_reaper", None)
    state = getattr(agent, "_workspace_state", None)
    if not key:
        yield
        return
    if reaper is None or not callable(state):
        with agent.lease_workspace_fleet(root, wait=wait):
            trace.event("TOOLS", "workspace_fleet_residency_untracked root=%s", root)
            yield
        return
    workspace_state: Any = state()
    lock, _executors, leases = workspace_state
    with lock:
        await_source_policy_settled(agent, lock, wait=wait)
        leases[target] = leases.get(target, 0) + 1
        reaper.residency[target] = reaper.residency.get(target, 0) + 1
    try:
        yield
    finally:
        with lock:
            remaining = leases.get(target, 1) - 1
            if remaining <= 0:
                leases.pop(target, None)
            else:
                leases[target] = remaining
            res_remaining = reaper.residency.get(target, 1) - 1
            if res_remaining <= 0:
                reaper.residency.pop(target, None)
            else:
                reaper.residency[target] = res_remaining


ReaperFactory = Callable[..., WorkspaceExecutorReaper]
