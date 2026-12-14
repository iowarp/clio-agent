"""State, descriptor extraction, and typed frame evidence for relay run views."""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from clio_agent.gact.native_work import now

__all__ = [
    "RelayRunViews",
    "RunViewEntry",
    "_card_view_outputs",
    "_entry_evidence",
    "_entry_line",
    "_extract_card_software",
    "_extract_outputs",
    "_extract_progress_info",
    "_extract_pvserver_from_served_addresses",
    "_extract_pvserver_from_structured",
    "_extract_structured_software",
    "_extract_timesteps_from_view_result",
    "_extract_view_descriptor",
    "_follow_signal",
    "_format_run_view_notice_payload",
    "_match_connector_versions",
    "_output_frame_signals",
    "_output_is_available",
    "_update_frame_evidence",
    "relay_run_views",
    "view_evidence",
    "view_evidence_line",
]

_MAX_TRANSIENT_RETRIES = 5
_RELAY_SVC_META = "ai.iowarp.relay/service"
_VIEW_SCHEMA = "clio.view-descriptor.v1"
_AVAILABLE_OUTPUT_STATES = frozenset(
    {"available", "finalized", "ready", "complete", "completed", "written"}
)
_UNAVAILABLE_OUTPUT_STATES = frozenset(
    {"producing", "pending", "missing", "failed", "error", "unavailable", "cancelled", "canceled"}
)


@dataclass
class RunViewEntry:
    """Tracked state for one declared view output of a relay operation."""

    operation_id: str
    handle: str
    session_id: str
    relay_server: str
    site: str
    kind: str
    output_name: str
    site_label: str = ""
    descriptor: dict[str, Any] = field(default_factory=dict)
    status: str = "pending"  # pending | waiting_for_frame | opening | open | failed
    tool_name: str = ""
    app_instance_id: str = ""
    pvserver: str | None = None
    failure_reason: str = ""
    failure_detail: str = ""
    first_frame_seen: bool = False
    first_frame_at: str | None = None
    later_frame_seen: bool = False
    frame_count: int = 0
    last_frame_at: str | None = None
    last_frame_epoch: float | None = None
    last_revision: int | None = None
    last_size: int | None = None
    last_visible_steps: int | None = None
    last_observed_at: str | None = None
    last_mtime: str | None = None
    opened_at: str | None = None
    opened_epoch: float | None = None
    created_epoch: float = field(default_factory=time.time)
    notified_open: bool = False
    notified_waiting: bool = False
    notified_failure_key: str = ""
    notified_first_frame: bool = False
    notified_later_frame: bool = False


class RelayRunViews:
    """Per-app registry of launch-time run views and their frame evidence."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[tuple[str, str], RunViewEntry] = {}
        self._by_handle: dict[str, set[tuple[str, str]]] = {}
        self._last_status_sig: dict[str, Any] = {}
        self._in_flight: set[str] = set()
        self._served_pvservers: dict[str, tuple[str, str]] = {}
        self._connector_versions: dict[str, tuple[str, str]] = {}
        self._applied_connector_versions: dict[str, str] = {}
        self._connector_version_lock: Any = None
        self._retry_counts: dict[str, int] = {}
        self._retry_tasks: dict[str, Any] = {}
        self.paraview_version_needed_retries: int = 0

    def next_retry_delay(self, operation_id: str) -> float | None:
        delays = (10.0, 20.0, 30.0, 45.0, 60.0)
        with self._lock:
            n = self._retry_counts.get(operation_id, 0)
            if n >= _MAX_TRANSIENT_RETRIES:
                return None
            self._retry_counts[operation_id] = n + 1
        return delays[min(n, len(delays) - 1)]

    def set_retry_task(self, operation_id: str, task_handle: Any) -> None:
        with self._lock:
            old = self._retry_tasks.get(operation_id)
            self._retry_tasks[operation_id] = task_handle
        if old is not None and old is not task_handle:
            cancel = getattr(old, "cancel", None)
            if callable(cancel):
                cancel()

    def cancel_retry(self, operation_id: str) -> None:
        with self._lock:
            old = self._retry_tasks.pop(operation_id, None)
            self._retry_counts.pop(operation_id, None)
        if old is not None:
            cancel = getattr(old, "cancel", None)
            if callable(cancel):
                cancel()

    def note_connector_version(
        self,
        *,
        connector_id: str,
        session_id: str,
        site: str,
        operation_id: str,
        version: str,
    ) -> None:
        """Remember a connector's software version reported by a relay service card."""
        cid = connector_id.strip()
        ver = version.strip()
        if not cid or not ver:
            return
        record = (ver, operation_id)
        with self._lock:
            if operation_id:
                self._connector_versions[f"{cid}:op:{operation_id}"] = record
            if session_id and site:
                self._connector_versions[f"{cid}:ss:{session_id}:{site}"] = record
            if site:
                self._connector_versions[f"{cid}:site:{site}"] = record

    def known_connector_version(
        self,
        *,
        connector_id: str,
        session_id: str,
        site: str,
        operation_id: str,
        app: Any = None,
    ) -> str | None:
        from clio_agent.gact.routes._compute_operations import (  # noqa: PLC0415
            is_operation_terminal,
        )

        cid = connector_id.strip()
        if not cid:
            return None
        with self._lock:
            candidates = [
                (key, self._connector_versions[key])
                for key in (
                    f"{cid}:op:{operation_id}" if operation_id else "",
                    f"{cid}:ss:{session_id}:{site}" if session_id and site else "",
                    f"{cid}:site:{site}" if site else "",
                )
                if key and key in self._connector_versions
            ]
        for _key, (version, svc_op_id) in candidates:
            if svc_op_id and is_operation_terminal(app, svc_op_id):
                self.evict_pvserver(svc_op_id)
                continue
            return version
        return None

    def note_pvserver(self, *, session_id: str, site: str, operation_id: str, address: str) -> None:
        if not address:
            return
        record = (address, operation_id)
        with self._lock:
            if operation_id:
                self._served_pvservers[f"op:{operation_id}"] = record
            if session_id and site:
                self._served_pvservers[f"ss:{session_id}:{site}"] = record

    def evict_pvserver(self, operation_id: str) -> None:
        """Forget any cached pvserver address or version belonging to ``operation_id``."""
        if not operation_id:
            return
        with self._lock:
            dead_keys = [
                k for k, (_, op_id) in self._served_pvservers.items() if op_id == operation_id
            ]
            for k in dead_keys:
                self._served_pvservers.pop(k, None)
            dead_ver_keys = [
                k for k, (_, op_id) in self._connector_versions.items() if op_id == operation_id
            ]
            for k in dead_ver_keys:
                self._connector_versions.pop(k, None)

    def known_pvserver(
        self,
        *,
        session_id: str,
        site: str,
        operation_id: str,
        app: Any = None,
    ) -> str | None:
        from clio_agent.gact.routes._compute_operations import (  # noqa: PLC0415
            is_operation_terminal,
        )

        with self._lock:
            candidates = [
                (key, self._served_pvservers[key])
                for key in (
                    f"op:{operation_id}" if operation_id else "",
                    f"ss:{session_id}:{site}" if session_id and site else "",
                )
                if key and key in self._served_pvservers
            ]
        for _key, (address, pv_op_id) in candidates:
            if pv_op_id and is_operation_terminal(app, pv_op_id):
                self.evict_pvserver(pv_op_id)
                continue
            return address
        return None

    def get_or_create(
        self,
        *,
        operation_id: str,
        handle: str,
        session_id: str,
        relay_server: str,
        site: str,
        kind: str,
        output_name: str,
        descriptor: dict[str, Any],
        site_label: str = "",
    ) -> RunViewEntry:
        key = (operation_id, output_name)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = RunViewEntry(
                    operation_id=operation_id,
                    handle=handle,
                    session_id=session_id,
                    relay_server=relay_server,
                    site=site,
                    site_label=site_label or site,
                    kind=kind,
                    output_name=output_name,
                    descriptor=dict(descriptor),
                )
                self._entries[key] = entry
            else:
                if handle:
                    entry.handle = handle
                if site and not entry.site:
                    entry.site = site
                if site_label and not entry.site_label:
                    entry.site_label = site_label
                if descriptor:
                    entry.descriptor = dict(descriptor)
            if handle:
                self._by_handle.setdefault(handle, set()).add(key)
            return entry

    def entries_for_handle(self, handle: str) -> list[RunViewEntry]:
        with self._lock:
            keys = list(self._by_handle.get(handle, ()))
            return [self._entries[k] for k in keys if k in self._entries]

    def entries_for_operation(self, operation_id: str) -> list[RunViewEntry]:
        with self._lock:
            return [e for (op, _), e in self._entries.items() if op == operation_id]

    def begin_check(
        self, operation_id: str, *, status_sig: Any = None, force: bool = False
    ) -> bool:
        """Allow a check only on a typed status change (or explicit ``force``), never on a timer."""
        with self._lock:
            if operation_id in self._in_flight:
                return False
            has_seen = operation_id in self._last_status_sig
            if not force and has_seen:
                if status_sig is None or self._last_status_sig[operation_id] == status_sig:
                    return False
            self._in_flight.add(operation_id)
            self._last_status_sig[operation_id] = status_sig
            return True

    def end_check(self, operation_id: str) -> None:
        with self._lock:
            self._in_flight.discard(operation_id)


def relay_run_views(app_or_history: Any) -> RelayRunViews:
    """Return the per-app ``RelayRunViews`` manager, creating it on first use."""

    state = getattr(app_or_history, "state", None)
    if state is not None:
        mgr = getattr(state, "relay_run_views", None)
        if not isinstance(mgr, RelayRunViews):
            mgr = RelayRunViews()
            state.relay_run_views = mgr
        history = getattr(state, "task_history", None)
        if history is not None and getattr(history, "_relay_run_views", None) is not mgr:
            history._relay_run_views = mgr
        return mgr
    mgr = getattr(app_or_history, "_relay_run_views", None)
    if isinstance(mgr, RelayRunViews):
        return mgr
    return RelayRunViews()


def _parse_iso_epoch(raw: str | None) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    if sec < 60:
        return f"{sec}s"
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return f"{mins}m{rem:02d}s"
    hours, mins = divmod(mins, 60)
    return f"{hours}h{mins:02d}m"


def _entry_evidence(entry: RunViewEntry, *, now_epoch: float | None = None) -> dict[str, Any]:
    now_s = time.time() if now_epoch is None else now_epoch
    since_last = (
        round(max(0.0, now_s - entry.last_frame_epoch), 1)
        if entry.last_frame_epoch is not None
        else None
    )
    anchor = entry.opened_epoch or entry.created_epoch
    empty_for = (
        round(max(0.0, now_s - anchor), 1) if not entry.first_frame_seen and anchor else None
    )
    return {
        "operation_id": entry.operation_id,
        "output": entry.output_name,
        "status": entry.status,
        "tool": entry.tool_name or None,
        "app_instance_id": entry.app_instance_id or None,
        "pvserver": entry.pvserver,
        "path": entry.descriptor.get("path"),
        "has_first_frame": entry.first_frame_seen,
        "has_later_frame": entry.later_frame_seen,
        "frame_count": entry.frame_count,
        "last_frame_at": entry.last_frame_at,
        "seconds_since_last_frame": since_last,
        "elapsed_without_frame_s": empty_for,
        "failure_reason": entry.failure_reason or None,
        "failure_detail": entry.failure_detail or None,
    }


def _entry_line(entry: RunViewEntry, *, now_epoch: float | None = None) -> str:
    ev = _entry_evidence(entry, now_epoch=now_epoch)
    name = entry.output_name or "view"
    if entry.status == "failed":
        reason = entry.failure_reason or "failed"
        detail = f": {entry.failure_detail}" if entry.failure_detail else ""
        return f"view {name}: failed ({reason}{detail})"
    where_parts: list[str] = []
    if entry.app_instance_id:
        where_parts.append(f"app_instance_id={entry.app_instance_id}")
    if entry.pvserver:
        where_parts.append(f"pvserver={entry.pvserver}")
    where = f" ({', '.join(where_parts)})" if where_parts else ""
    first = "yes" if ev["has_first_frame"] else "no"
    later = "yes" if ev["has_later_frame"] else "no"
    if ev["seconds_since_last_frame"] is not None:
        age = _format_duration(ev["seconds_since_last_frame"])
    elif ev["elapsed_without_frame_s"] is not None:
        age = f"none (empty for {_format_duration(ev['elapsed_without_frame_s'])})"
    else:
        age = "none"
    return (
        f"view {name}: {entry.status}{where} | "
        f"first_frame={first}, later_frame={later}, frames={ev['frame_count']}, "
        f"time_since_last_frame={age}"
    )


def view_evidence(app: Any, handle: str) -> list[dict[str, Any]]:
    """Typed view + frame evidence for all declared views of ``handle``."""

    if app is None or not handle:
        return []
    entries = relay_run_views(app).entries_for_handle(handle)
    if not entries:
        return []
    now_s = time.time()
    return [_entry_evidence(entry, now_epoch=now_s) for entry in entries]


def view_evidence_line(app: Any, handle: str) -> str:
    """Compact one-line summary of view + frame evidence for ``handle``."""

    if app is None or not handle:
        return ""
    entries = relay_run_views(app).entries_for_handle(handle)
    if not entries:
        return ""
    now_s = time.time()
    return "; ".join(_entry_line(entry, now_epoch=now_s) for entry in entries)


def _extract_software_entries(raw: Any) -> list[dict[str, str]]:
    """Return validated typed ``[{name, version}]`` software records."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        ver = str(item.get("version") or "").strip()
        if not name or not ver:
            continue
        key = (name.lower(), ver)
        if key not in seen:
            seen.add(key)
            out.append({"name": name, "version": ver})
    return out


def _extract_card_software(card: Mapping[str, Any]) -> list[dict[str, str]]:
    """Return typed ``[{name, version}]`` software declared on a relay job card."""
    if not isinstance(card, Mapping):
        return []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    sources: list[Any] = [card.get("software")]
    components = card.get("components")
    if isinstance(components, list):
        for comp in components:
            if isinstance(comp, Mapping):
                sources.append(comp.get("software"))
    for src in sources:
        for item in _extract_software_entries(src):
            key = (item["name"].lower(), item["version"])
            if key not in seen:
                seen.add(key)
                out.append(item)
    return out


def _extract_structured_software(structured: Mapping[str, Any]) -> list[dict[str, str]]:
    """Return typed ``[{name, version}]`` software from a relay structured result."""
    if not isinstance(structured, Mapping):
        return []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    job = structured.get("job")
    for source in (job, structured):
        if not isinstance(source, Mapping):
            continue
        for item in _extract_card_software(source):
            key = (item["name"].lower(), item["version"])
            if key not in seen:
                seen.add(key)
                out.append(item)
    return out


def _match_connector_versions(software: list[dict[str, str]]) -> list[tuple[str, str]]:
    """Match typed card software names to connectors declaring an agent-settable ``version`` need."""
    if not software:
        return []
    from clio_agent.connectors import state as connectors_state  # noqa: PLC0415

    by_name: dict[str, str] = {}
    for entry in connectors_state.all_entries().values():
        need = entry.need("version")
        if need is None or need.kind != "value" or not need.agent_settable:
            continue
        for candidate in (entry.id, entry.name, entry.kit):
            norm = str(candidate or "").strip().lower()
            if norm:
                by_name.setdefault(norm, entry.id)

    matched: list[tuple[str, str]] = []
    seen_connectors: set[str] = set()
    for item in software:
        cid = by_name.get(item["name"].strip().lower())
        if cid and cid not in seen_connectors:
            seen_connectors.add(cid)
            matched.append((cid, item["version"]))
    return matched


def _extract_pvserver_link_state(structured: Mapping[str, Any]) -> str | None:
    """Return ``result.endpoint.link.state`` when present on a relay structured result."""
    result = structured.get("result")
    if not isinstance(result, Mapping):
        return None
    endpoint = result.get("endpoint")
    if not isinstance(endpoint, Mapping):
        return None
    link = endpoint.get("link")
    if not isinstance(link, Mapping):
        return None
    state = str(link.get("state") or "").strip().lower()
    return state or None


def _extract_pvserver_from_endpoint(
    endpoint: Mapping[str, Any],
    *,
    service_hint: str = "",
) -> str | None:
    link = endpoint.get("link")
    if isinstance(link, Mapping):
        link_state = str(link.get("state") or "").strip().lower()
        if link_state and link_state != "up":
            return None
    ports = endpoint.get("ports")
    if not isinstance(ports, list):
        return None
    hint = service_hint.lower()
    fallback: str | None = None
    for port in ports:
        if not isinstance(port, Mapping):
            continue
        addr = str(port.get("address") or "").strip()
        if not addr:
            host = str(port.get("host") or "").strip()
            pnum = port.get("port")
            if host and pnum:
                addr = f"{host}:{pnum}"
        if not addr:
            continue
        name = str(port.get("name") or "").lower()
        proto = str(port.get("protocol") or "").lower()
        if "pvserver" in name or "paraview" in name or "pvserver" in proto:
            return addr
        if fallback is None and ("paraview" in hint or "pvserver" in hint):
            fallback = addr
    return fallback


def _extract_pvserver_from_card(card: Mapping[str, Any]) -> str | None:
    """Extract a ready pvserver address directly from a relay job card (no describe needed)."""
    if not isinstance(card, Mapping):
        return None
    hint_parts = [
        str(card.get("service") or ""),
        str(card.get("package") or ""),
        str(card.get("name") or ""),
    ]
    comps = card.get("components")
    if isinstance(comps, list):
        for comp in comps:
            if isinstance(comp, Mapping):
                hint_parts.append(str(comp.get("package") or comp.get("component") or ""))
    hint = " ".join(hint_parts).lower()
    endpoint = card.get("endpoint")
    if isinstance(endpoint, Mapping):
        found = _extract_pvserver_from_endpoint(endpoint, service_hint=hint)
        if found:
            return found
    ports = card.get("ports")
    if isinstance(ports, list):
        found = _extract_pvserver_from_endpoint({"ports": ports}, service_hint=hint)
        if found:
            return found
    return None


def _extract_pvserver_from_structured(structured: Mapping[str, Any]) -> str | None:
    result = structured.get("result")
    if not isinstance(result, Mapping):
        return None
    endpoint = result.get("endpoint")
    if not isinstance(endpoint, Mapping):
        return None
    raw_meta = structured.get("_meta")
    service_hint = (
        str(raw_meta.get(_RELAY_SVC_META, "")) if isinstance(raw_meta, Mapping) else ""
    ).lower()
    return _extract_pvserver_from_endpoint(endpoint, service_hint=service_hint)


def _extract_pvserver_from_served_addresses(app: Any, *, site: str) -> str | None:
    from clio_agent.gact.routes._compute_operations import (  # noqa: PLC0415
        _read_json_retry,
        is_operation_terminal,
        operation_store_dirs,
    )

    if site:
        try:
            for directory in operation_store_dirs(app):
                for path in sorted(
                    directory.glob("op_*.json"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )[:30]:
                    doc = _read_json_retry(path)
                    if not isinstance(doc, Mapping):
                        continue
                    if str(doc.get("kind") or "").lower() != "serve":
                        continue
                    if str(doc.get("state") or "").lower() != "running":
                        continue
                    if str(doc.get("site") or "").strip().lower() != site.strip().lower():
                        continue
                    found = _extract_pvserver_from_structured(doc)
                    if found:
                        return found
        except Exception:  # noqa: BLE001
            pass

    store = getattr(getattr(app, "state", None), "mcp_app_served_addresses", None)
    if isinstance(store, Mapping):
        for key, entry in store.items():
            svc = str(getattr(entry, "service", "") or "").lower()
            if "pvserver" not in svc and "paraview" not in svc:
                continue
            entry_op_id = str(getattr(entry, "operation_id", "") or key or "").strip()
            if entry_op_id.startswith("op_") and is_operation_terminal(app, entry_op_id):
                continue
            ports = getattr(entry, "ports", None)
            if isinstance(ports, Mapping):
                for pname, addr in ports.items():
                    if addr and (
                        "pvserver" in str(pname).lower() or "paraview" in str(pname).lower()
                    ):
                        return str(addr)
                for addr in ports.values():
                    if addr:
                        return str(addr)
    return None


def _extract_outputs(structured: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Merge ``outputs`` and ``result.progress.outputs``, preferring newer revisions."""

    by_key: dict[str, Mapping[str, Any]] = {}
    sources: list[Any] = [structured.get("outputs")]
    result = structured.get("result")
    if isinstance(result, Mapping):
        progress = result.get("progress")
        if isinstance(progress, Mapping):
            sources.append(progress.get("outputs"))
    for seq in sources:
        if not isinstance(seq, list):
            continue
        for item in seq:
            if not isinstance(item, Mapping):
                continue
            key = str(item.get("name") or item.get("path") or "").strip()
            if not key:
                continue
            prev = by_key.get(key)
            if prev is None:
                by_key[key] = item
                continue
            prev_raw = prev.get("metadata")
            prev_meta = prev_raw if isinstance(prev_raw, Mapping) else {}
            cur_raw = item.get("metadata")
            cur_meta = cur_raw if isinstance(cur_raw, Mapping) else {}
            prev_rev = prev_meta.get("revision") or 0
            cur_rev = cur_meta.get("revision") or 0
            if (isinstance(cur_rev, int) and isinstance(prev_rev, int) and cur_rev >= prev_rev) or (
                "view" in cur_meta and "view" not in prev_meta
            ):
                by_key[key] = item
    return list(by_key.values())


def _extract_progress_info(structured: Mapping[str, Any]) -> tuple[int | None, str | None]:
    """Return ``(visible_steps, latest_pace_at)`` from ``result.progress``."""

    result = structured.get("result")
    if not isinstance(result, Mapping):
        return None, None
    progress = result.get("progress")
    if not isinstance(progress, Mapping):
        return None, None
    data = progress.get("data")
    if not isinstance(data, Mapping):
        return None, None
    vis = data.get("visible_steps")
    visible_steps = vis if isinstance(vis, int) and not isinstance(vis, bool) else None
    pace = data.get("pace")
    pace_at = str(pace.get("to_at") or "").strip() or None if isinstance(pace, Mapping) else None
    return visible_steps, pace_at


def _extract_timesteps_from_view_result(wire: Mapping[str, Any]) -> int:
    structured = wire.get("structuredContent")
    if not isinstance(structured, Mapping):
        return 0
    for key in ("timesteps", "time_steps", "steps"):
        val = structured.get(key)
        if isinstance(val, list):
            return len(val)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
    frame = structured.get("frame")
    if isinstance(frame, Mapping):
        steps = frame.get("timesteps") or frame.get("steps")
        if isinstance(steps, list):
            return len(steps)
        if isinstance(steps, int) and not isinstance(steps, bool) and steps > 0:
            return steps
        if frame.get("step") is not None or frame.get("time") is not None:
            return 1
    return 0


_POSIX_ROOT_DIRS = frozenset(
    {
        "mnt",
        "home",
        "tmp",
        "var",
        "opt",
        "usr",
        "etc",
        "srv",
        "data",
        "scratch",
        "work",
        "project",
        "projects",
        "users",
        "gpfs",
        "lus",
        "p",
        "cfs",
        "grand",
        "eagle",
        "global",
        "pscratch",
    }
)


def _extract_execution_dir(structured: Mapping[str, Any]) -> str | None:
    """Extract the run's remote execution directory from a relay structured result."""
    result = structured.get("result")
    if isinstance(result, Mapping):
        progress = result.get("progress")
        if isinstance(progress, Mapping):
            data = progress.get("data")
            if isinstance(data, Mapping):
                ex = str(data.get("execution") or "").strip()
                if ex:
                    return ex
        ex = str(result.get("execution") or "").strip()
        if ex:
            return ex
    job = structured.get("job")
    if isinstance(job, Mapping):
        ex = str(job.get("execution") or "").strip()
        if ex:
            return ex
    return None


def _resolve_descriptor_path(
    descriptor: dict[str, Any],
    *,
    execution: str | None = None,
    output_path: str | None = None,
) -> dict[str, Any]:
    """Ensure ``descriptor['path']`` includes the run's execution directory."""
    raw = str(descriptor.get("path") or "").strip()
    if not raw or not execution or not execution.startswith("/"):
        return descriptor
    base = execution.rstrip("/")
    if not raw.startswith("/"):
        return {**descriptor, "path": f"{base}/{raw}"}
    if not raw.startswith(base + "/") and raw != base:
        stripped = raw.lstrip("/")
        first = stripped.split("/", 1)[0].lower()
        matches_output = bool(
            output_path
            and output_path.startswith(base + "/")
            and (
                output_path == f"{base}/{stripped}"
                or output_path.rstrip("/").endswith(stripped.rsplit("/", 1)[0].rstrip("/"))
            )
        )
        if matches_output or (first and first not in _POSIX_ROOT_DIRS):
            return {**descriptor, "path": f"{base}/{stripped}"}
    return descriptor


def _extract_view_descriptor(
    output: Mapping[str, Any],
    *,
    execution: str | None = None,
) -> dict[str, Any] | None:
    """Extract a ``clio.view-descriptor.v1`` descriptor from a relay output.

    Supports both ``output.metadata.view`` (the canonical relay schema) and a
    published view-bearing output that carries ``path`` plus ``reader`` directly
    (e.g. an ``initial`` snapshot output).
    """
    raw_meta = output.get("metadata")
    meta = raw_meta if isinstance(raw_meta, Mapping) else {}
    output_path = str(output.get("path") or "").strip() or None
    view_desc = meta.get("view")
    if isinstance(view_desc, Mapping):
        if view_desc.get("schema") and view_desc.get("schema") != _VIEW_SCHEMA:
            return None
        return _resolve_descriptor_path(
            dict(view_desc), execution=execution, output_path=output_path
        )
    path = output_path or ""
    reader = str(output.get("reader") or meta.get("reader") or "").strip()
    if path and reader:
        fmt = str(output.get("format") or meta.get("format") or "").strip()
        growing = output.get("growing")
        if growing is None:
            growing = meta.get("growing")
        return _resolve_descriptor_path(
            {
                "schema": _VIEW_SCHEMA,
                "path": path,
                "reader": reader,
                "format": fmt,
                "growing": bool(growing) if isinstance(growing, bool) else False,
            },
            execution=execution,
            output_path=output_path,
        )
    return None


def _output_state(output: Mapping[str, Any]) -> str:
    """Return normalized output state from top-level ``state`` or ``metadata.state``."""
    top = str(output.get("state") or "").strip().lower()
    if top:
        return top
    raw_meta = output.get("metadata")
    meta = raw_meta if isinstance(raw_meta, Mapping) else {}
    return str(meta.get("state") or "").strip().lower()


def _output_size(output: Mapping[str, Any]) -> int | None:
    """Return integer byte size from top-level ``size`` or ``metadata.size``."""
    size = output.get("size")
    if isinstance(size, int) and not isinstance(size, bool):
        return size
    raw_meta = output.get("metadata")
    meta = raw_meta if isinstance(raw_meta, Mapping) else {}
    msize = meta.get("size")
    if isinstance(msize, int) and not isinstance(msize, bool):
        return msize
    return None


def _card_view_outputs(card: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """Return declared view/output records carried on a relay job card, or ``None`` if absent."""
    if not isinstance(card, Mapping):
        return None
    for key in ("views", "outputs"):
        raw = card.get(key)
        if isinstance(raw, list):
            return [dict(item) for item in raw if isinstance(item, Mapping)]
    return None


def _follow_signal(descriptor: Mapping[str, Any]) -> str:
    """Return the descriptor's ``follow.signal`` (default ``reader-time-steps`` per v1 schema)."""
    follow = descriptor.get("follow")
    if isinstance(follow, Mapping):
        sig = str(follow.get("signal") or "").strip().lower()
        if sig in {"reader-time-steps", "file-count", "mtime"}:
            return sig
    return "reader-time-steps"


def _nonneg_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _output_frame_signals(
    output: Mapping[str, Any], descriptor: Mapping[str, Any]
) -> tuple[int | None, str | None]:
    """Read explicit typed frame count and mtime from ``output`` honoring ``follow.signal``.

    Never treats ``observed_at``, raw byte ``size``, or generic JARVIS ``revision`` as a frame.
    """
    raw_meta = output.get("metadata")
    meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
    signal = _follow_signal(descriptor)

    if signal == "file-count":
        count_keys: tuple[str, ...] = ("frame_count", "frames", "file_count")
    elif signal == "mtime":
        count_keys = ("frame_count", "frames")
    else:
        count_keys = ("frame_count", "frames", "timesteps", "step_count")

    reported_count: int | None = None
    for container in (output, meta):
        for key in count_keys:
            val = _nonneg_int(container.get(key))
            if val is not None:
                reported_count = val if reported_count is None else max(reported_count, val)

    reported_mtime: str | None = None
    if signal == "mtime":
        for container in (output, meta):
            for key in ("mtime_ns", "mtime"):
                raw_m = container.get(key)
                if raw_m is not None and not isinstance(raw_m, bool):
                    text = str(raw_m).strip()
                    if text:
                        reported_mtime = text
                        break
            if reported_mtime is not None:
                break

    return reported_count, reported_mtime


def _output_is_available(output: Mapping[str, Any], descriptor: Mapping[str, Any]) -> bool:
    """Return True only when ``output`` itself carries positive evidence of a readable frame."""
    reported_count, _ = _output_frame_signals(output, descriptor)
    if reported_count is not None:
        return reported_count > 0
    state = _output_state(output)
    if state in _AVAILABLE_OUTPUT_STATES:
        return True
    size = _output_size(output)
    has_bytes = size is not None and size > 0
    if state in _UNAVAILABLE_OUTPUT_STATES:
        return state in {"producing", "pending"} and has_bytes
    if has_bytes:
        return True
    if not state:
        raw_meta = output.get("metadata")
        meta = raw_meta if isinstance(raw_meta, Mapping) else {}
        rev = meta.get("revision")
        if isinstance(rev, int) and not isinstance(rev, bool) and rev >= 1:
            return True
    return False


def _update_frame_evidence(
    entry: RunViewEntry,
    *,
    output: Mapping[str, Any] | None = None,
    visible_steps: int | None = None,
    pace_at: str | None = None,
    view_timesteps: int = 0,
) -> tuple[bool, bool]:
    """Update frame counters on ``entry`` from real frame signals per ``follow.signal``.

    Run-level solver progress (``visible_steps`` / ``pace_at``), JARVIS ``observed_at``
    timestamps, raw byte ``size`` growth, and generic artifact ``revision`` ticks are NOT
    counted as view frames. Returns ``(first_arrived, later_arrived)``.
    """
    del visible_steps, pace_at
    was_first = entry.first_frame_seen
    was_later = entry.later_frame_seen
    now_iso = now()
    now_epoch = time.time()

    output_ready = (
        _output_is_available(output, entry.descriptor) if isinstance(output, Mapping) else False
    )
    if not output_ready and view_timesteps <= 0:
        return False, False

    raw_meta = output.get("metadata") if isinstance(output, Mapping) else None
    meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
    observed_at = str(meta.get("observed_at") or "").strip() or None
    state = _output_state(output) if isinstance(output, Mapping) else ""
    is_growing = bool(entry.descriptor.get("growing"))
    signal = _follow_signal(entry.descriptor)
    reported_count, reported_mtime = (
        _output_frame_signals(output, entry.descriptor)
        if isinstance(output, Mapping)
        else (None, None)
    )

    new_count = entry.frame_count
    explicit = max(view_timesteps, reported_count or 0)
    if explicit > 0:
        new_count = max(new_count, explicit)
    elif output_ready:
        if signal == "mtime" and reported_mtime is not None:
            if entry.frame_count == 0:
                new_count = 1
            elif entry.last_mtime is not None and reported_mtime != entry.last_mtime:
                new_count = entry.frame_count + 1
        elif entry.frame_count == 0 and (not is_growing or state in _AVAILABLE_OUTPUT_STATES):
            new_count = 1

    if reported_mtime is not None:
        entry.last_mtime = reported_mtime

    if new_count > entry.frame_count:
        entry.frame_count = new_count
        ts = observed_at or now_iso
        entry.last_frame_at = ts
        entry.last_frame_epoch = _parse_iso_epoch(ts) or now_epoch

    if entry.frame_count >= 1 and not entry.first_frame_seen:
        entry.first_frame_seen = True
        entry.first_frame_at = entry.last_frame_at or now_iso
    if entry.frame_count >= 2 and not entry.later_frame_seen:
        entry.later_frame_seen = True

    return (not was_first and entry.first_frame_seen), (not was_later and entry.later_frame_seen)


_STDERR_SPLIT_RE = re.compile(r"\n?Server stderr \(([^)]+)\):\n", re.DOTALL)


def _format_run_view_notice_payload(
    entry: RunViewEntry, *, state: str
) -> tuple[str, dict[str, Any]]:
    """Build structured injection text + metadata for a run-view notice."""
    payload: dict[str, Any] = {
        "state": state,
        "operation_id": entry.operation_id,
        "output": entry.output_name,
    }
    wait_reason = str(entry.descriptor.get("_waiting_reason") or "").strip()
    if state == "waiting_for_frame":
        path = str(entry.descriptor.get("path") or "").strip()
        if path:
            payload["path"] = path
    elif state == "waiting_for_service":
        payload["reason"] = wait_reason or "service_not_ready"
        detail = str(entry.descriptor.get("_waiting_detail") or "").strip()
        if detail:
            payload["detail"] = detail
        path = str(entry.descriptor.get("path") or "").strip()
        if path:
            payload["path"] = path
    else:
        payload["reason"] = entry.failure_reason or "failed"
        match = _STDERR_SPLIT_RE.search(entry.failure_detail)
        if match:
            payload["app_error"] = entry.failure_detail[: match.start()].strip()
            payload["log_path"] = match.group(1).strip()
            stderr_body = entry.failure_detail[match.end() :].strip()
            if stderr_body:
                payload["stderr"] = stderr_body
        else:
            payload["app_error"] = entry.failure_detail.strip()
    text = f"[clio: relay_run_view]\n{json.dumps(payload, ensure_ascii=False)}"
    meta = {
        "origin": "relay_run_view",
        "operation_id": entry.operation_id,
        "output": entry.output_name,
        "state": state,
        "reason": entry.failure_reason or wait_reason or state,
    }
    return text, meta
