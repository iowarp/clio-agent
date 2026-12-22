"""The ARC working set of a session that stays in memory (resident set, #889).

The resident set (:mod:`clio_agent.gact.resident_ledgers`) never evicts a session a view
or running work uses. Before this module it kept every ARC scope such a session had ever
loaded, so a long live conversation held its whole decoded history (330 MB for one
session on the take rig) and grew with each turn until the global byte cap forced
evictions of OTHER sessions.

A session that stays resident now keeps only the scopes it is reading:

* a scope it has not read for the idle TTL is dropped (cause ``idle_ttl``);
* if it still holds more ARC bytes than ``active_session_arc_bytes``, its least recently
  read scopes are dropped until it fits (cause ``capacity``). A scope read within the
  last ``grace_s`` and the most recently read scope are always kept, so the scopes of a
  turn in progress are never dropped under it.

Dropping a scope loses nothing: ARC writes through to clio-core, and the next read
reloads the same records (:meth:`~clio_agent.arc.segment_cache.ScopeCache.shed_scope`).
The agent sees the same context, compaction and history search; only the CPU cost of
the reload changes. Each drop is audited with the typed reason ``scope_shed``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from clio_agent.gact.off_loop import schedule_off_loop
from clio_agent.gact.resident_reasons import resident_ledger_reason_payload

__all__ = [
    "ScopeShed",
    "SessionScopes",
    "bound_working_sets",
    "plan_active_ledger_sheds",
    "plan_scope_sheds",
    "shed_scopes_off_loop",
]


def plan_active_ledger_sheds(
    ledgers: Mapping[str, tuple[int, float]],
    *,
    now: float,
    grace_s: float,
    budget_bytes: int,
    protect: str = "",
) -> list[tuple[str, int]]:
    """Return ``(session_id, nbytes)`` for active ledgers exceeding ``budget_bytes`` past ``grace_s``."""
    if budget_bytes <= 0:
        return []
    return [
        (sid, nbytes)
        for sid, (nbytes, last_access) in ledgers.items()
        if sid != protect and nbytes > budget_bytes and (now - last_access) >= grace_s
    ]


@dataclass(frozen=True)
class ScopeShed:
    """Scopes of one session to drop from memory, and why."""

    session_id: str
    scopes: tuple[str, ...]
    cause: str  # "idle_ttl" | "capacity"


@dataclass(frozen=True)
class SessionScopes:
    """A snapshot of one session's cached ARC scopes: bytes and last read per scope."""

    sizes: Mapping[str, int]
    touched: Mapping[str, float]


def plan_scope_sheds(
    sessions: Mapping[str, SessionScopes],
    *,
    now: float,
    idle_ttl_s: float,
    grace_s: float,
    budget_bytes: int,
) -> list[ScopeShed]:
    """Which cached scopes each session should drop (pure; no I/O, no locks)."""

    plan: list[ScopeShed] = []
    for sid, snap in sessions.items():
        order = sorted(snap.sizes, key=lambda scope: snap.touched.get(scope, 0.0))
        idle = [s for s in order[:-1] if now - snap.touched.get(s, 0.0) > idle_ttl_s]
        if idle:
            plan.append(ScopeShed(sid, tuple(idle), "idle_ttl"))
        held = sum(snap.sizes.values()) - sum(snap.sizes[s] for s in idle)
        if held <= budget_bytes:
            continue
        shed: list[str] = []
        idle_set = set(idle)
        for scope in order[:-1]:
            if held <= budget_bytes or now - snap.touched.get(scope, 0.0) <= grace_s:
                break
            if scope in idle_set:
                continue
            shed.append(scope)
            held -= snap.sizes[scope]
        if shed:
            plan.append(ScopeShed(sid, tuple(shed), "capacity"))
    return plan


def bound_working_sets(
    sessions: Mapping[str, SessionScopes],
    *,
    now: float,
    idle_ttl_s: float,
    grace_s: float,
    budget_bytes: int,
    shed_scope: Callable[[str, str], bool],
    audit: Callable[[dict[str, Any]], None],
) -> None:
    """Plan the sheds of the sessions kept resident and dispatch them off the loop."""

    plan = plan_scope_sheds(
        sessions, now=now, idle_ttl_s=idle_ttl_s, grace_s=grace_s, budget_bytes=budget_bytes
    )
    if plan:
        sizes = {sid: snap.sizes for sid, snap in sessions.items()}
        shed_scopes_off_loop(plan, shed_scope=shed_scope, sizes=sizes, audit=audit)


def shed_scopes_off_loop(
    plan: list[ScopeShed],
    *,
    shed_scope: Callable[[str, str], bool],
    sizes: Mapping[str, Mapping[str, int]],
    audit: Callable[[dict[str, Any]], None],
) -> None:
    """Drop the planned scopes off the event loop (a drop waits on the scope's lock)."""

    def run() -> None:
        for item in plan:
            dropped = [scope for scope in item.scopes if shed_scope(item.session_id, scope)]
            if not dropped:
                continue
            held = sizes.get(item.session_id, {})
            audit(
                resident_ledger_reason_payload(
                    "scope_shed",
                    session_id=item.session_id,
                    cause=item.cause,
                    scopes=len(dropped),
                    bytes=sum(held.get(scope, 0) for scope in dropped),
                )
            )

    schedule_off_loop(run, label="resident_ledger.scope_shed")


def shed_oversized_active_ledgers(
    lock: Any,
    resident: dict[str, Any],
    *,
    now: float,
    grace_s: float,
    budget_bytes: int,
    protect: str,
    on_drop: Callable[[int], None],
    audit: Callable[[dict[str, Any]], None],
) -> int:
    """Drop full in-RAM message lists for active sessions above the ledger budget."""

    shed_entries: list[tuple[str, int]] = []
    with lock:
        snap = {sid: (e.nbytes, e.last_access) for sid, e in resident.items()}
        for sid, _ in plan_active_ledger_sheds(
            snap, now=now, grace_s=grace_s, budget_bytes=budget_bytes, protect=protect
        ):
            entry = resident.pop(sid, None)
            if entry is not None:
                on_drop(entry.nbytes)
                shed_entries.append((sid, entry.nbytes))
    for sid, nbytes in shed_entries:
        audit(
            resident_ledger_reason_payload(
                "active_ledger_shed", session_id=sid, bytes=nbytes, budget_bytes=budget_bytes
            )
        )
    return len(shed_entries)
