"""What a live MCP App view reports reaches the agent (MA8 to MA10; owner module).

A view reports context with ``ui/update-model-context``; the surface posts it to
``PUT /v1/sessions/{sid}/mcp-apps/{app_id}/model-context``. The last report of each
app instance is stored with the session's context in clio-core: the session record's
metadata under :data:`APP_CONTEXT_KEY`, keyed by ``app_instance_id`` (no fifth store;
the in-memory registry record keeps no copy).

Two paths put it in model text, through one function (:func:`app_context_block`):

* a message the person types: the turn-start working state carries one block per live
  app that reported context or offers its own tools (:func:`app_context_injection`,
  source :data:`APP_CONTEXT_SOURCE`). As working state it is recorded only when it
  changed and is offered again after a compaction;
* a message the view sends itself (``ui/message``): its block follows the message text.

"Live" is the registry's admitted records for the session (an app the person closed
or one that expired is not live).
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Mapping
from typing import Any

__all__ = [
    "APP_CONTEXT_KEY",
    "APP_CONTEXT_SOURCE",
    "MAX_MODEL_CONTEXT_BYTES",
    "AppContextTooLarge",
    "app_context_block",
    "app_context_injection",
    "forget_app_context",
    "forget_closed_app",
    "provenance",
    "retire_views_for_operation",
    "stored_app_context",
    "store_app_context",
]

#: Session metadata key (one clio-core session record) holding each app's last report.
APP_CONTEXT_KEY = "mcp_app_context"
#: The injection source and core reminder (``clio.reminder.mcp_app_context``).
APP_CONTEXT_SOURCE = "mcp_app_context"
#: One app's context, as encoded JSON (MA10: the existing 128 KiB cap).
MAX_MODEL_CONTEXT_BYTES = 128 * 1024

_LOCK = threading.Lock()


class AppContextTooLarge(ValueError):
    """A report over :data:`MAX_MODEL_CONTEXT_BYTES` (the route answers 413)."""


def _entries(app: Any, sid: str) -> dict[str, dict[str, Any]]:
    session = app.state.sessions.get(sid)
    metadata = getattr(session, "metadata", None)
    rows = metadata.get(APP_CONTEXT_KEY) if isinstance(metadata, Mapping) else None
    return {str(k): dict(v) for k, v in rows.items()} if isinstance(rows, Mapping) else {}


def _body_link_state(body: Mapping[str, Any]) -> str:
    """Extract a view's reported ``link_state`` from an ``update-model-context`` payload."""
    for candidate in (body, body.get("structuredContent"), body.get("state")):
        if isinstance(candidate, Mapping):
            raw = candidate.get("link_state")
            if isinstance(raw, str) and raw.strip():
                return raw.strip().lower()
    return ""


def store_app_context(app: Any, record: Any, body: Mapping[str, Any]) -> dict[str, Any]:
    """Store the view's latest report for ``record``; return its provenance.

    If the view reports ``link_state == "stopped"`` after its linked relay run(s)
    finished, retire the view with ``reason="run_ended"`` instead of recording a
    stale host-failure report into the live View context.

    Raises:
        AppContextTooLarge: the encoded report is over the cap; nothing is stored.
    """
    encoded = json.dumps(dict(body), sort_keys=True, default=str).encode("utf-8")
    if len(encoded) > MAX_MODEL_CONTEXT_BYTES:
        raise AppContextTooLarge("MCP App model context is too large")
    if _body_link_state(body) == "stopped":
        ops = _linked_operations(app, record.session_id, record)
        if ops and all(_operation_ended(app, op) for op in ops):
            from clio_agent.gact.mcp_apps import _registry  # noqa: PLC0415

            _registry(app).remove(record.app_instance_id, reason="run_ended")
            return provenance(None)
    digest = hashlib.sha256(encoded).hexdigest()
    entry = {
        "server": record.source_namespace or "",
        "tool": record.tool_name,
        "resource_uri": record.resource_uri,
        "context": json.loads(encoded),
        "sha256": digest,
        "bytes": len(encoded),
        "reported_at": time.time(),
    }
    with _LOCK:
        rows = _entries(app, record.session_id)
        previous = rows.get(record.app_instance_id) or {}
        if previous.get("sha256") == digest:
            return provenance(previous)
        rows[record.app_instance_id] = entry
        app.state.sessions.update(record.session_id, metadata_patch={APP_CONTEXT_KEY: rows})
    return provenance(entry)


def stored_app_context(app: Any, sid: str, app_instance_id: str) -> dict[str, Any] | None:
    """The stored report of one app instance (read from clio-core), or ``None``."""
    return _entries(app, sid).get(app_instance_id)


def forget_app_context(app: Any, sid: str, app_instance_id: str) -> None:
    """Drop a closed app's report (it is no longer what the person sees)."""
    with _LOCK:
        rows = _entries(app, sid)
        if rows.pop(app_instance_id, None) is not None:
            app.state.sessions.update(sid, metadata_patch={APP_CONTEXT_KEY: rows})


def forget_closed_app(app: Any, sid: str, app_instance_id: str) -> None:
    """A closed app leaves the agent's view: its report, its tools and its looks go."""
    from clio_agent.gact.mcp_app_look import look_table  # noqa: PLC0415
    from clio_agent.gact.mcp_app_tools import app_tool_table  # noqa: PLC0415

    app_tool_table(app).drop_app(sid, app_instance_id)
    look_table(app).drop_app(sid, app_instance_id)
    if app.state.sessions.get(sid) is not None:
        forget_app_context(app, sid, app_instance_id)


def provenance(entry: Mapping[str, Any] | None) -> dict[str, Any]:
    """What a message records about the context it carried (never the context)."""
    entry = entry or {}
    return {
        "present": bool(entry.get("context")),
        "sha256": str(entry.get("sha256") or ""),
        "bytes": int(entry.get("bytes") or 0),
    }


def _ended_operations(app: Any) -> set[str]:
    state = getattr(app, "state", None)
    if state is None:
        return set()
    ended = getattr(state, "_ended_relay_operations", None)
    if not isinstance(ended, set):
        ended = set()
        state._ended_relay_operations = ended
    return ended


def _linked_operations(app: Any, sid: str, record: Any) -> set[str]:
    """Relay operation IDs governing ``record``'s lifecycle.

    When a view is linked to one or more simulation ``run`` entries in
    :mod:`.relay_run_views`, those run operations govern its lifetime (so a
    companion ``serve`` operation like ``pvserver`` does not keep the view alive
    after the run finishes). Otherwise fall back to ``served_operations``.
    """
    from clio_agent.gact.mcp_app_link import served_operations  # noqa: PLC0415

    run_ops: set[str] = set()
    tool_input_text = json.dumps(getattr(record, "tool_input", None) or {}, default=str)
    mgr = getattr(getattr(app, "state", None), "relay_run_views", None)
    entries = getattr(mgr, "_entries", None)
    if isinstance(entries, Mapping):
        for entry in entries.values():
            if getattr(entry, "session_id", "") != sid:
                continue
            op = str(getattr(entry, "operation_id", "") or "").strip()
            if not op:
                continue
            if getattr(entry, "app_instance_id", "") == record.app_instance_id:
                run_ops.add(op)
                continue
            entry_pv = str(getattr(entry, "pvserver", "") or "").strip()
            entry_path = str((getattr(entry, "descriptor", None) or {}).get("path") or "").strip()
            if (entry_pv and entry_pv in tool_input_text) or (
                entry_path and entry_path in tool_input_text
            ):
                run_ops.add(op)
    if run_ops:
        return run_ops

    served_ops: set[str] = set()
    for item in served_operations(app, record):
        op = str(item.get("operation") or "").strip()
        if op:
            served_ops.add(op)
    return served_ops


def _operation_ended(app: Any, operation_id: str) -> bool:
    """Whether ``operation_id`` has reached a terminal state."""
    from clio_agent.gact.routes._compute_operations import is_operation_terminal  # noqa: PLC0415

    if operation_id in _ended_operations(app):
        return True
    if is_operation_terminal(app, operation_id):
        return True
    history = getattr(getattr(app, "state", None), "task_history", None)
    snapshots = getattr(history, "all_snapshots", None)
    if callable(snapshots):
        items = snapshots()
        if not isinstance(items, (list, tuple)):
            return False
        for snap in items:
            meta = getattr(snap, "metadata", None)
            card = meta.get("ai.iowarp.relay/job") if isinstance(meta, Mapping) else None
            if not isinstance(card, Mapping):
                continue
            card_op = str(card.get("operation_id") or "")
            if card_op != operation_id:
                continue
            kind = str(card.get("kind") or getattr(snap, "tool", "") or "").strip().lower()
            status = str(getattr(snap, "status", "") or "").strip().lower()
            if kind == "serve" and status == "completed":
                continue
            if getattr(snap, "terminal_at", None) is not None:
                return True
    return False


def retire_views_for_operation(app: Any, sid: str, operation_id: str) -> list[str]:
    """Retire open MCP App views in ``sid`` whose only linked run is ``operation_id``."""
    from clio_agent.gact.mcp_apps import _registry  # noqa: PLC0415

    if not operation_id:
        return []
    _ended_operations(app).add(operation_id)
    registry = _registry(app)
    retired: list[str] = []
    for record in list(registry.records_for_session(sid)):
        ops = _linked_operations(app, sid, record)
        if operation_id not in ops:
            continue
        other_live = any(op != operation_id and not _operation_ended(app, op) for op in ops)
        if not other_live:
            registry.remove(record.app_instance_id, reason="run_ended")
            retired.append(record.app_instance_id)
    return retired


def _retire_ended_run_views(app: Any, sid: str, records: list[Any]) -> list[Any]:
    """Retire any record whose linked relay run(s) have all ended; return the rest."""
    from clio_agent.gact.mcp_apps import _registry  # noqa: PLC0415

    registry = _registry(app)
    live: list[Any] = []
    for record in records:
        ops = _linked_operations(app, sid, record)
        if ops and all(_operation_ended(app, op) for op in ops):
            registry.remove(record.app_instance_id, reason="run_ended")
            continue
        live.append(record)
    return live


def view_kept_alive(app: Any, record: Any) -> bool:
    """Whether ``record`` must not be TTL-evicted while idle.

    An open view on a live run, a view backed by a live service (e.g. a running
    ParaView server) whose run has not ended, or a view currently held on screen
    by a UI surface stays resolvable until its run ends, its server stops, it is
    replaced, or the person closes it. Never acquires the registry lock.
    """
    from clio_agent.gact.mcp_app_look import look_table  # noqa: PLC0415

    sid = getattr(record, "session_id", "")
    app_id = getattr(record, "app_instance_id", "")
    if sid and app_id and look_table(app).shown(sid, app_id):
        return True
    ops = _linked_operations(app, sid, record) if sid else set()
    if ops:
        return any(not _operation_ended(app, op) for op in ops)
    service = getattr(record, "service", None)
    return service is not None and getattr(service, "refusal", None) is None


def _join_unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _compact_app_context(context: Any, *, max_chars: int = 1_500) -> str:
    """Compact digest of an open view's modelContext; never dumps huge raw view JSON."""
    if not context:
        return ""
    raw = json.dumps(context, sort_keys=True, default=str)
    if len(raw) <= max_chars:
        return raw
    if isinstance(context, dict):
        keys = ", ".join(sorted(str(k) for k in context))
        head = raw[: max(200, max_chars - len(keys) - 120)]
        return f"{head}... ({len(raw):,} chars total; top-level keys: {keys})"
    return f"{raw[: max_chars - 60]}... ({len(raw):,} chars total)"


def app_context_block(
    app: Any,
    sid: str,
    *,
    server: str,
    tool: str,
    context: Any = None,
    views: list[dict[str, Any]] | None = None,
    tools: list[str] | None = None,
    shown: bool = False,
    shown_count: int = 0,
    state_keys: str = "",
) -> str:
    """The one block a live app (or server's live views) adds to model text
    (``clio.reminder.mcp_app_context``).

    ``shown``: a surface holds the view, so ``look_at_view`` can see it (CM1).
    """
    from clio_agent import injections  # noqa: PLC0415

    text = injections.render(
        APP_CONTEXT_SOURCE,
        {
            "server": server or "server",
            "tool": tool or "a tool",
            "context": _compact_app_context(context),
            "views": views or [],
            "tools": ", ".join(tools or ()),
            "shown": "yes" if shown else "",
            "shown_count": shown_count if views else (1 if shown else 0),
            "state_keys": state_keys,
        },
        app=app,
        session_id=sid,
    )
    return text or ""


def app_context_injection(app: Any, sid: str) -> str:
    """The turn's block for live apps currently open in the UI, grouped by server.

    A view that a UI surface claimed and later unloaded (tab closed, replaced, or lease
    lapsed) is omitted; views whose server stopped or linked relay run ended are retired.
    Per-server boilerplate (state keys, tools, ``look_at_view`` hint) is emitted once per
    server while each view's own reported context is kept whole.
    """
    from clio_agent.gact.mcp_app_look import look_table  # noqa: PLC0415
    from clio_agent.gact.mcp_app_state_keys import record_state_words  # noqa: PLC0415
    from clio_agent.gact.mcp_app_tools import offered_names_by_app  # noqa: PLC0415
    from clio_agent.gact.mcp_apps import _registry  # noqa: PLC0415

    records = _registry(app).records_for_session(sid)
    if not records:
        return ""
    records = _retire_ended_run_views(app, sid, records)
    if not records:
        return ""
    rows = _entries(app, sid)
    tools = offered_names_by_app(app, sid)
    looks = look_table(app)
    by_server: dict[str, list[tuple[Any, Any, list[str], bool]]] = {}
    for record in sorted(records, key=lambda r: r.created_at):
        entry = rows.get(record.app_instance_id) or {}
        names = tools.get(record.app_instance_id, [])
        shown = looks.shown(sid, record.app_instance_id)
        if looks.claimed(sid, record.app_instance_id) and not shown:
            continue
        if not entry.get("context") and not names and not shown:
            continue
        server = record.source_namespace or ""
        by_server.setdefault(server, []).append((record, entry.get("context"), names, shown))

    blocks: list[str] = []
    for server, group in by_server.items():
        if len(group) == 1:
            record, ctx, names, shown = group[0]
            block = app_context_block(
                app,
                sid,
                server=server,
                tool=record.tool_name,
                context=ctx,
                tools=names,
                shown=shown,
                state_keys=record_state_words(app, sid, record),
            )
        else:
            view_rows = [
                {
                    "tool": record.tool_name or "a tool",
                    "context": json.dumps(ctx, sort_keys=True, default=str) if ctx else "",
                    "shown": "yes" if v_shown else "",
                }
                for record, ctx, _names, v_shown in group
            ]
            shown_count = sum(1 for _rec, _ctx, _names, v_shown in group if v_shown)
            merged_tools = _join_unique(
                [name for _rec, _ctx, names, _shown in group for name in names]
            )
            merged_keys = _join_unique(
                [
                    part.strip()
                    for record, _ctx, _names, _shown in group
                    for part in record_state_words(app, sid, record).split(",")
                    if part.strip()
                ]
            )
            block = app_context_block(
                app,
                sid,
                server=server,
                tool=group[0][0].tool_name,
                views=view_rows,
                tools=merged_tools,
                shown=shown_count > 0,
                shown_count=shown_count,
                state_keys=", ".join(merged_keys),
            )
        if block:
            blocks.append(block)
    return "\n\n".join(blocks)
