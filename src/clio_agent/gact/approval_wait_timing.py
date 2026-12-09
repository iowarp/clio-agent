"""Per-tool approval-wait timing and wait-excluded execution duration (#68).

Records each human approval wait (opened timestamp, answered timestamp, wait duration,
grant/action, permission id, and kind/target) against the waiting tool call AND every
enclosing ancestor call (e.g. a ``browser_host`` ask inside ``browser_open`` inside
``run_python``).

When a tool call completes, :func:`finalize_call_timing` merges any overlapping wait
intervals and intersects them with the tool's own ``[started_epoch, completed_epoch]``
execution window so:

- ``duration_ms`` retains wall time from ``started`` to ``completed``.
- ``wait_duration_ms`` is the total time this call waited on human approval (both
  before-start asks and nested asks during execution).
- ``run_duration_ms`` is ``duration_ms`` minus only the portion of approval waits that
  overlapped ``[started_epoch, completed_epoch]`` — never double-subtracting pre-start
  waits that finished before ``started_epoch``.
- ``approval_waits`` lists each recorded ask in chronological order.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from clio_agent.gact import tool_call_nesting as nesting
from clio_agent.tools.tool_observation import peek_call_identity

_LOCK = threading.Lock()
_MAX_TRACKED_CALLS = 4096

# call_id -> parent_call_id
_PARENT_BY_CALL: dict[str, str] = {}
# call_id -> list of (opened_epoch, answered_epoch, wait_record)
_WAITS_BY_CALL: dict[str, list[tuple[float, float, dict[str, Any]]]] = {}
# call_id -> list of (started_epoch, completed_epoch, startup_record)
_STARTUPS_BY_CALL: dict[str, list[tuple[float, float, dict[str, Any]]]] = {}


@dataclass(frozen=True)
class CallTiming:
    """Separated execution, startup, and approval-wait timing for one completed tool call."""

    duration_ms: float
    run_duration_ms: float
    wait_duration_ms: float
    approval_waits: list[dict[str, Any]]
    startup_duration_ms: float = 0.0
    startups: list[dict[str, Any]] = ()  # type: ignore[assignment]


def _iso_from_epoch(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _prune_oldest(mapping: dict[str, Any]) -> None:
    while len(mapping) > _MAX_TRACKED_CALLS:
        oldest = next(iter(mapping))
        mapping.pop(oldest, None)


def register_call_parent(call_id: str, parent_call_id: str) -> None:
    """Record ``parent_call_id`` as the enclosing call of ``call_id``."""
    cid = str(call_id or "").strip()
    pid = str(parent_call_id or "").strip()
    if not cid or not pid or cid == pid:
        return
    with _LOCK:
        _PARENT_BY_CALL[cid] = pid
        _prune_oldest(_PARENT_BY_CALL)


def _active_call_ids(
    row: Mapping[str, Any],
    extra_call_ids: Iterable[str] = (),
) -> list[str]:
    """Collect the direct waiting call id(s) plus every enclosing ancestor call id."""
    from clio_agent.gact.tool_observer import _OBSERVER_CALL_IDS  # noqa: PLC0415

    seeds: list[str] = []

    def _add(value: Any) -> None:
        cid = str(value or "").strip()
        if cid and cid not in seeds:
            seeds.append(cid)

    tool_call = row.get("tool_call")
    if isinstance(tool_call, Mapping):
        _add(tool_call.get("call_id"))
    attribution = row.get("attribution")
    if isinstance(attribution, Mapping):
        _add(attribution.get("call_id"))
    for cid in extra_call_ids:
        _add(cid)
    _add(_OBSERVER_CALL_IDS.get())
    _add(peek_call_identity())
    _add(nesting.PARENT_CALL_ID.get())

    if not seeds:
        return []

    collected: list[str] = []
    seen: set[str] = set()
    with _LOCK:
        for seed in seeds:
            cur: str | None = seed
            while cur and cur not in seen:
                seen.add(cur)
                collected.append(cur)
                cur = _PARENT_BY_CALL.get(cur)
    return collected


def _build_wait_record(
    row: Mapping[str, Any],
    *,
    opened_epoch: float,
    answered_epoch: float,
) -> dict[str, Any]:
    """Build the structured approval-wait record from the resolved permission row."""
    wait_ms = round(max(0.0, (answered_epoch - opened_epoch) * 1000.0), 3)
    tool_call = row.get("tool_call")
    tool_name = ""
    host = ""
    if isinstance(tool_call, Mapping):
        tool_name = str(tool_call.get("tool_name") or "").strip()
        tool_input = tool_call.get("input")
        if isinstance(tool_input, Mapping):
            host = str(tool_input.get("host") or "").strip()
    kind = str(row.get("kind") or tool_name or "").strip()
    grant = str(row.get("action") or row.get("status") or "").strip()
    record: dict[str, Any] = {
        "permission_id": str(row.get("id") or ""),
        "opened_at": str(row.get("created_at") or _iso_from_epoch(opened_epoch)),
        "answered_at": str(row.get("resolved_at") or _iso_from_epoch(answered_epoch)),
        "wait_ms": wait_ms,
        "grant": grant,
    }
    if kind:
        record["kind"] = kind
    if host:
        record["host"] = host
    return record


@contextmanager
def track_approval_wait(
    row: Mapping[str, Any],
    *,
    call_ids: Iterable[str] = (),
) -> Iterator[None]:
    """Measure one human approval wait and attribute it to the call and its ancestors."""
    target_calls = _active_call_ids(row, call_ids)
    opened_epoch = time.time()
    try:
        yield
    finally:
        answered_epoch = time.time()
        # Re-check active call ids in case attribution was populated before exit.
        all_targets = list(dict.fromkeys([*target_calls, *_active_call_ids(row, call_ids)]))
        if all_targets:
            record = _build_wait_record(
                row,
                opened_epoch=opened_epoch,
                answered_epoch=answered_epoch,
            )
            entry = (opened_epoch, answered_epoch, record)
            with _LOCK:
                for cid in all_targets:
                    _WAITS_BY_CALL.setdefault(cid, []).append(entry)
                _prune_oldest(_WAITS_BY_CALL)


def active_call_ids(extra_call_ids: Iterable[str] = ()) -> tuple[str, ...]:
    """Capture the active tool call id(s) and every enclosing ancestor on this thread."""
    return tuple(_active_call_ids({}, extra_call_ids))


def record_startup(
    component: str,
    *,
    label: str = "",
    started_epoch: float,
    completed_epoch: float,
    call_ids: Iterable[str] = (),
) -> None:
    """Record one cold-start phase against the active call(s) and their ancestors."""
    comp = str(component or "").strip()
    if not comp:
        return
    targets = _active_call_ids({}, call_ids)
    if not targets:
        return
    start_s = min(started_epoch, completed_epoch)
    end_s = max(started_epoch, completed_epoch)
    record: dict[str, Any] = {
        "component": comp,
        "label": str(label or comp).strip() or comp,
        "started_at": _iso_from_epoch(start_s),
        "completed_at": _iso_from_epoch(end_s),
        "duration_ms": round(max(0.0, (end_s - start_s) * 1000.0), 3),
    }
    entry = (start_s, end_s, record)
    with _LOCK:
        for cid in targets:
            _STARTUPS_BY_CALL.setdefault(cid, []).append(entry)
        _prune_oldest(_STARTUPS_BY_CALL)


@contextmanager
def track_startup(
    component: str,
    *,
    label: str = "",
    call_ids: Iterable[str] = (),
) -> Iterator[None]:
    """Measure one cold-start phase and attribute it to the call and its ancestors."""
    captured = active_call_ids(call_ids)
    started_epoch = time.time()
    try:
        yield
    finally:
        completed_epoch = time.time()
        all_targets = list(dict.fromkeys([*captured, *active_call_ids(call_ids)]))
        record_startup(
            component,
            label=label,
            started_epoch=started_epoch,
            completed_epoch=completed_epoch,
            call_ids=all_targets,
        )


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted((min(a, b), max(a, b)) for a, b in intervals)
    merged: list[tuple[float, float]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _subtract_intervals(
    intervals: list[tuple[float, float]],
    excluded: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Return portions of merged ``intervals`` not covered by merged ``excluded``."""
    if not intervals or not excluded:
        return list(intervals)
    remaining: list[tuple[float, float]] = []
    for start, end in intervals:
        cur = start
        for ex_start, ex_end in excluded:
            if ex_end <= cur:
                continue
            if ex_start >= end:
                break
            if ex_start > cur:
                remaining.append((cur, ex_start))
            cur = max(cur, ex_end)
            if cur >= end:
                break
        if cur < end:
            remaining.append((cur, end))
    return remaining


def _intersect_window(
    intervals: list[tuple[float, float]],
    window_start: float | None,
    window_end: float,
) -> list[tuple[float, float]]:
    if window_start is None or window_end <= window_start:
        return []
    clipped: list[tuple[float, float]] = []
    for start, end in intervals:
        lo = max(start, window_start)
        hi = min(end, window_end)
        if hi > lo:
            clipped.append((lo, hi))
    return clipped


def finalize_call_timing(
    call_id: str,
    *,
    started_epoch: float | None,
    completed_epoch: float,
) -> CallTiming:
    """Consume recorded waits and startups for ``call_id`` and compute separated timing."""
    duration_ms = max(0.0, (completed_epoch - started_epoch) * 1000.0) if started_epoch else 0.0
    cid = str(call_id or "").strip()
    with _LOCK:
        entries = _WAITS_BY_CALL.pop(cid, []) if cid else []
        startup_entries = _STARTUPS_BY_CALL.pop(cid, []) if cid else []
        if cid:
            _PARENT_BY_CALL.pop(cid, None)
    merged_waits = _merge_intervals([(s, e) for s, e, _ in entries])
    wait_duration_ms = sum((end - start) * 1000.0 for start, end in merged_waits)
    in_run_waits = _intersect_window(merged_waits, started_epoch, completed_epoch)
    in_run_wait_ms = sum((end - start) * 1000.0 for start, end in in_run_waits)
    run_duration_ms = max(0.0, duration_ms - in_run_wait_ms)
    waits = [dict(rec) for _, _, rec in sorted(entries, key=lambda item: item[0])]

    merged_startups = _merge_intervals([(s, e) for s, e, _ in startup_entries])
    in_run_startups = _intersect_window(merged_startups, started_epoch, completed_epoch)
    non_wait_startups = _subtract_intervals(in_run_startups, in_run_waits)
    startup_duration_ms = round(
        min(run_duration_ms, sum((end - start) * 1000.0 for start, end in non_wait_startups)),
        3,
    )
    startups = [dict(rec) for _, _, rec in sorted(startup_entries, key=lambda item: item[0])]
    return CallTiming(
        duration_ms=duration_ms,
        run_duration_ms=run_duration_ms,
        wait_duration_ms=wait_duration_ms,
        approval_waits=waits,
        startup_duration_ms=startup_duration_ms,
        startups=startups,
    )


def finalize_timing_fields(
    call_id: str,
    started_epoch: float | None,
    completed_epoch: float,
) -> dict[str, Any]:
    """Finalize ``call_id`` and return wire-ready timing fields in one call."""
    return timing_fields(
        finalize_call_timing(call_id, started_epoch=started_epoch, completed_epoch=completed_epoch)
    )


def timing_fields(timing: CallTiming) -> dict[str, Any]:
    """Wire-ready timing fields for ``tool.call.completed``, ledger, and v3 projections."""
    fields: dict[str, Any] = {
        "duration_ms": timing.duration_ms,
        "run_duration_ms": timing.run_duration_ms,
        "wait_duration_ms": timing.wait_duration_ms,
    }
    if timing.approval_waits:
        fields["approval_waits"] = timing.approval_waits
    if timing.startups:
        fields["startup_duration_ms"] = timing.startup_duration_ms
        fields["startups"] = list(timing.startups)
    return fields


def projected_timing_fields(
    part: Mapping[str, Any],
    current: Mapping[str, Any],
) -> dict[str, Any]:
    """Project timing fields including waits and cold-start phases."""
    out: dict[str, Any] = {
        "duration_ms": (
            part["duration_ms"]
            if part.get("duration_ms") is not None
            else current.get("duration_ms")
        )
    }
    for key in ("run_duration_ms", "wait_duration_ms", "startup_duration_ms"):
        value = part.get(key) if part.get(key) is not None else current.get(key)
        if value is not None:
            out[key] = value
    for key in ("approval_waits", "startups"):
        value = part.get(key) or current.get(key)
        if value:
            out[key] = value
    return out


__all__ = [
    "CallTiming",
    "active_call_ids",
    "finalize_call_timing",
    "finalize_timing_fields",
    "projected_timing_fields",
    "record_startup",
    "register_call_parent",
    "timing_fields",
    "track_approval_wait",
    "track_startup",
]
