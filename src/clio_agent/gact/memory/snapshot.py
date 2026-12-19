"""The system-prompt memory block (Core + newest-first Index), pinned for a session's life.

At the first turn of a session (root conversation, fork, or delegated subagent) the
server assembles ``## Memory`` for ``self.system_prompt``:

* **Core memory**: always-injected documents (``profile`` and ``preferences`` by default,
  plus any document the user pinned with ``pinned: true``; ``pinned: false`` demotes a
  document out of Core), budgeted in tokens at ``memory.core_max_tokens`` (1,500). Core
  documents that exceed the remaining Core budget never drop silently: they spill into
  the top of the Index.
* **Index**: a newest-first one-line summary of every other memory document, budgeted in
  tokens at ``memory.index_max_tokens`` (2,000) with no item-count ceiling, expanded on
  demand via ``memory_search`` or ``memory_read`` (the same progressive-disclosure
  pattern skills use). When older documents exceed the Index budget, the tail reports
  how many were omitted and where ``memory_search`` / ``memory_read`` finds them.

The snapshot is pinned in session metadata (:data:`SNAPSHOT`) so ``self.system_prompt``
remains byte-identical across every turn and ReAct step of the session, preserving the
provider prompt cache. Delegated subagents inherit their parent session's pinned
snapshot when their memory scopes match.
"""

from __future__ import annotations

from collections import deque
from typing import Any

from clio_agent import injections
from clio_agent.arc.memory_document import SINGLETON_CATEGORIES, MemoryDocument
from clio_agent.gact.memory.policy import session_policy, setting
from clio_agent.gact.memory.service import MemoryService, StoredDocument
from clio_agent.gact.memory.usage import UsageCounters, document_subject
from clio_agent.gact.session_kind import session_kind

#: Session metadata holding the pinned snapshot.
SNAPSHOT = "memory_snapshot"
#: The injection source and its fixed marker.
SOURCE = "memory"
MARKER = "## Memory"
CORE_HEADING = "### Core memory"
_SCOPE_LABEL = {"user": "Account"}
_UNAVAILABLE_EMITTED: deque[str] = deque(maxlen=128)


def _tokens(text: str) -> int:
    return (len(text) + 3) // 4


def _scope_label(scope: str) -> str:
    return _SCOPE_LABEL.get(scope, "This workspace")


def _effective_tier(stored: Any) -> str:
    pinned = getattr(stored.document, "pinned", None)
    if pinned is True:
        return "core"
    if pinned is False:
        return "index"
    return "core" if stored.name.category in SINGLETON_CATEGORIES else "index"


def _newest_key(stored: Any) -> tuple[tuple[int, ...], str]:
    stamp = str(getattr(stored.document, "updated", "") or "")
    return (tuple(-ord(ch) for ch in stamp), str(stored.name))


def _core_order_key(
    stored: Any, scope_rank: dict[str, int]
) -> tuple[int, int, tuple[int, ...], str]:
    rank = scope_rank.get(str(stored.name.scope), len(scope_rank))
    if stored.name.category in SINGLETON_CATEGORIES:
        singleton_idx = SINGLETON_CATEGORIES.index(stored.name.category)
        return (rank, singleton_idx, (), str(stored.name))
    stamp = str(getattr(stored.document, "updated", "") or "")
    return (rank, len(SINGLETON_CATEGORIES), tuple(-ord(ch) for ch in stamp), str(stored.name))


def _document_lines(stored: StoredDocument, empty: str | None) -> list[str]:
    document: MemoryDocument = stored.document
    title = f"#### {_scope_label(stored.name.scope)} {document.category} ({stored.name})"
    lines = [title]
    lines.extend(f"- {fact.text} (fact {fact.id})" for fact in document.live_facts)
    if not document.live_facts and empty:
        lines.append(empty)
    return lines


def _truncated_first_core_lines(stored: StoredDocument, cap: int) -> tuple[list[str], int]:
    """Keep newest live facts when a single Core document exceeds ``cap``."""
    document: MemoryDocument = stored.document
    title = f"#### {_scope_label(stored.name.scope)} {document.category} ({stored.name})"
    live = list(document.live_facts)
    kept_rev: list[str] = []
    reserve = _tokens(title) + 18
    used = reserve
    for fact in reversed(live):
        line = f"- {fact.text} (fact {fact.id})"
        cost = _tokens(line)
        if kept_rev and used + cost > cap:
            break
        kept_rev.append(line)
        used += cost
    kept = list(reversed(kept_rev))
    dropped = max(0, len(live) - len(kept))
    lines = [title, *kept]
    if dropped:
        lines.append(
            f"- {dropped} earlier facts in {stored.name}; read full document with memory_read."
        )
    return lines, dropped


def _index_line(stored: Any, *, overflow: bool = False) -> str:
    doc = stored.document
    live_count = len(getattr(doc, "live_facts", ()) or ())
    updated = str(getattr(doc, "updated", "") or "")[:10]
    details: list[str] = []
    if overflow:
        details.append("core overflow")
    if live_count:
        details.append(f"{live_count} fact" if live_count == 1 else f"{live_count} facts")
    if updated:
        details.append(updated)
    suffix = f" [{', '.join(details)}]" if details else ""
    return f"- {stored.name} ({stored.name.category}): {doc.description}{suffix}"


def _allocate_core_and_index(
    documents: list[Any],
    scopes: tuple[str, ...],
    *,
    core_cap: int,
    index_cap: int,
    empty_line: str | None = None,
) -> dict[str, Any]:
    """Partition ``documents`` into budgeted Core blocks, newest-first Index lines, and overflow."""
    scope_rank = {scope: idx for idx, scope in enumerate(scopes)}
    core_docs = sorted(
        [
            stored
            for stored in documents
            if _effective_tier(stored) == "core" and getattr(stored.document, "live_facts", None)
        ],
        key=lambda stored: _core_order_key(stored, scope_rank),
    )
    index_docs = sorted(
        [
            stored
            for stored in documents
            if _effective_tier(stored) == "index"
            and (
                stored.name.category not in SINGLETON_CATEGORIES
                or bool(getattr(stored.document, "live_facts", None))
            )
        ],
        key=_newest_key,
    )

    core_blocks: list[list[str]] = []
    loaded_names: list[str] = []
    core_overflow_docs: list[Any] = []
    core_used = 0
    for stored in core_docs:
        block = _document_lines(stored, empty_line)
        cost = _tokens("\n".join(block))
        if core_used + cost <= core_cap:
            core_blocks.append(block)
            loaded_names.append(str(stored.name))
            core_used += cost
        elif not core_blocks:
            trunc_block, dropped = _truncated_first_core_lines(stored, core_cap)
            core_blocks.append(trunc_block)
            loaded_names.append(str(stored.name))
            core_used += _tokens("\n".join(trunc_block))
            if dropped:
                core_overflow_docs.append(stored)
        else:
            core_overflow_docs.append(stored)

    overflow_names = {str(stored.name) for stored in core_overflow_docs}
    index_candidates: list[tuple[Any, bool]] = [
        *((stored, True) for stored in core_overflow_docs),
        *((stored, False) for stored in index_docs if str(stored.name) not in overflow_names),
    ]
    index_lines: list[str] = []
    indexed_names: list[str] = []
    index_used = 0
    for stored, is_overflow in index_candidates:
        line = _index_line(stored, overflow=is_overflow)
        cost = _tokens(line)
        if index_used + cost > index_cap:
            break
        index_lines.append(line)
        indexed_names.append(str(stored.name))
        index_used += cost

    omitted_candidates = [stored for stored, _ in index_candidates[len(index_lines) :]]
    omitted_names = [str(stored.name) for stored in omitted_candidates]
    prompt_state: dict[str, str] = {}
    loaded_set = set(loaded_names)
    indexed_set = set(indexed_names)
    omitted_set = set(omitted_names)
    for stored in documents:
        key = str(stored.name)
        if key in overflow_names and key not in loaded_set:
            prompt_state[key] = "core_overflow" if key in indexed_set else "omitted"
        elif key in loaded_set:
            prompt_state[key] = "core_overflow" if key in overflow_names else "core"
        elif key in indexed_set:
            prompt_state[key] = "indexed"
        elif key in omitted_set:
            prompt_state[key] = "omitted"
        else:
            prompt_state[key] = "empty"

    return {
        "core_blocks": core_blocks,
        "loaded": loaded_names,
        "core_overflow": [str(s.name) for s in core_overflow_docs],
        "index_candidates_count": len(index_candidates),
        "index_lines": index_lines,
        "indexed": indexed_names,
        "omitted": len(omitted_candidates),
        "omitted_names": omitted_names,
        "omitted_scopes": list(dict.fromkeys(str(s.name.scope) for s in omitted_candidates)),
        "core_tokens": core_used,
        "core_max_tokens": core_cap,
        "index_tokens": index_used,
        "index_max_tokens": index_cap,
        "prompt_state": prompt_state,
    }


def prompt_budget_projection(documents: list[Any], scopes: tuple[str, ...]) -> dict[str, Any]:
    """Return Core vs Index budget status and per-document ``prompt_state`` for the UI."""
    core_cap = max(1, int(setting("memory.core_max_tokens", 1500)))
    index_cap = max(1, int(setting("memory.index_max_tokens", 2000)))
    alloc = _allocate_core_and_index(documents, scopes, core_cap=core_cap, index_cap=index_cap)
    return {
        "placement": "system_prompt",
        "core_max_tokens": core_cap,
        "core_tokens_used": alloc["core_tokens"],
        "core_count": len(alloc["loaded"]),
        "core_overflow_count": len(alloc["core_overflow"]),
        "index_max_tokens": index_cap,
        "index_tokens_used": alloc["index_tokens"],
        "index_count": len(alloc["indexed"]),
        "index_omitted_count": alloc["omitted"],
        "prompt_state": alloc["prompt_state"],
    }


def build_snapshot(
    service: MemoryService,
    usage: UsageCounters,
    scopes: tuple[str, ...],
    *,
    app: Any = None,
    session_id: str = "",
) -> dict[str, Any]:
    """Assemble the snapshot of ``scopes``: Core block + newest-first summarized Index."""
    _ = usage  # Index is ordered newest-first; build_snapshot makes 0 per-doc usage RPCs.

    def say(piece: str, **variables: Any) -> str | None:
        return injections.render(piece, variables, app=app, session_id=session_id)

    documents = service.documents(scopes)
    core_cap = max(1, int(setting("memory.core_max_tokens", 1500)))
    index_cap = max(1, int(setting("memory.index_max_tokens", 2000)))
    alloc = _allocate_core_and_index(documents, scopes, core_cap=core_cap, index_cap=index_cap)
    core_blocks = alloc["core_blocks"]
    index_lines = alloc["index_lines"]
    omitted = alloc["omitted"]

    lines = [MARKER, *filter(None, [say(SOURCE)])]
    if core_blocks:
        lines.extend(["", CORE_HEADING])
        for idx, block in enumerate(core_blocks):
            if idx > 0:
                lines.append("")
            lines.extend(block)
    if index_lines or omitted:
        lines.extend(
            ["", *filter(None, [say("memory_index", count=alloc["index_candidates_count"])])]
        )
        lines.extend(index_lines)
        if omitted:
            scope_hint = ", ".join(alloc["omitted_scopes"] or scopes)
            lines.extend(filter(None, [say("memory_omitted", omitted=omitted, scopes=scope_hint)]))
    text = "\n".join(lines) if core_blocks or index_lines or omitted else ""
    return {
        "text": text,
        "placement": "system_prompt",
        "loaded": alloc["loaded"],
        "core": alloc["loaded"],
        "core_overflow": alloc["core_overflow"],
        "indexed": alloc["indexed"],
        "omitted": omitted,
        "tokens": {
            "core": alloc["core_tokens"],
            "core_max": core_cap,
            "index": alloc["index_tokens"],
            "index_max": index_cap,
            "total": _tokens(text) if text else 0,
        },
    }


def wants_snapshot(app: Any, session: Any) -> bool:
    """Whether ``session`` carries a snapshot (conversations, forks, and delegated subagents)."""
    if session_kind(session) not in ("conversation", "branch", "agent"):
        return False
    policy = session_policy(app, session)
    return policy.enabled and not policy.curator


def _inherited_parent_snapshot(
    app: Any, session: Any, scopes: tuple[str, ...]
) -> dict[str, Any] | None:
    """Reuse an ancestor session's pinned snapshot for a delegated subagent in the same scopes."""
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is None:
        return None
    seen: set[str] = {str(getattr(session, "id", "") or "")}
    parent_id = str(getattr(session, "parent_session_id", "") or "")
    while parent_id and parent_id not in seen:
        seen.add(parent_id)
        parent = sessions.get(parent_id)
        if parent is None:
            return None
        if wants_snapshot(app, parent) and session_policy(app, parent).scopes == scopes:
            return session_snapshot(app, parent)
        parent_id = str(getattr(parent, "parent_session_id", "") or "")
    return None


def session_snapshot(app: Any, session: Any) -> dict[str, Any] | None:
    """The session's pinned snapshot, assembling and pinning it on first use.

    Call off the event loop. ``None`` when the session carries no snapshot.
    """
    if not wants_snapshot(app, session):
        return None
    pinned = (session.metadata or {}).get(SNAPSHOT)
    if isinstance(pinned, dict) and "text" in pinned:
        return pinned
    policy = session_policy(app, session)
    if session_kind(session) == "agent":
        inherited = _inherited_parent_snapshot(app, session, policy.scopes)
        if inherited is not None:
            app.state.sessions.update(session.id, metadata_patch={SNAPSHOT: inherited})
            return inherited
    from clio_agent.gact.memory.runtime import memory_service, memory_usage  # noqa: PLC0415

    service = memory_service(app)
    usage = memory_usage(app)
    snapshot = build_snapshot(service, usage, policy.scopes, app=app, session_id=session.id)
    app.state.sessions.update(session.id, metadata_patch={SNAPSHOT: snapshot})
    for name in snapshot["loaded"]:
        usage.note(f"snapshot:{session.id}", document_subject(name), "loaded")
    usage.finish(f"snapshot:{session.id}", completed=False)
    return snapshot


def memory_snapshot_text(app: Any, sid: str, session: Any, turn_id: str) -> str:
    """This session's ``## Memory`` system-prompt section, or ``""`` when absent.

    When memory cannot be read (History mode, clio-core unavailable) the turn still
    runs, and the typed reason is recorded once per turn as ``memory.snapshot.unavailable``.
    """
    from clio_agent.errors import ClioError  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

    if not injections.active(SOURCE, app=app, session_id=sid):
        return ""
    try:
        current = app.state.sessions.get(sid) or session
        snapshot = session_snapshot(app, current)
    except ClioError as error:
        reason = str((getattr(error, "details", {}) or {}).get("reason") or error.error_type)
        dedup_key = f"{sid}:{turn_id}"
        if dedup_key not in _UNAVAILABLE_EMITTED:
            _UNAVAILABLE_EMITTED.append(dedup_key)
            _emit_semantic_event(
                app,
                sid,
                "memory.snapshot.unavailable",
                turn_id=turn_id,
                status="failed",
                summary="Long-term memory could not be loaded for this turn.",
                actor={"role": "runtime", "component": "memory"},
                payload={"reason": reason, "error": str(error)},
            )
        return ""
    return snapshot["text"] if snapshot else ""


def prepare_session_memory(app: Any, sid: str, session: Any, turn_id: str) -> str:
    """Pin the session's ``## Memory`` snapshot off-loop during turn prologue."""
    return memory_snapshot_text(app, sid, session, turn_id)


def system_prompt_memory(agent_def: Any) -> str:
    """Return the active session's ``## Memory`` block for ``self.system_prompt``."""
    if (getattr(agent_def, "metadata", None) or {}).get("bare"):
        return ""
    from clio_agent.gact import context  # noqa: PLC0415

    app = context.active_app()
    sid = context.active_session_id()
    if app is None or not sid:
        return ""
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    session = sessions.get(sid) if sessions is not None else None
    if session is None:
        return ""
    return memory_snapshot_text(app, sid, session, context.active_turn_id() or sid)


__all__ = [
    "CORE_HEADING",
    "MARKER",
    "SNAPSHOT",
    "SOURCE",
    "build_snapshot",
    "memory_snapshot_text",
    "prepare_session_memory",
    "prompt_budget_projection",
    "session_snapshot",
    "system_prompt_memory",
    "wants_snapshot",
]
