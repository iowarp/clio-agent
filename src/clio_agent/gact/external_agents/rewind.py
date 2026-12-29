"""Recovery records for a peer checkpoint and the corresponding CLIO transcript."""

from __future__ import annotations

from hashlib import sha256
from typing import Any
from uuid import uuid4

from clio_agent.gact.conversation_copy import copy_conversation, stored_messages
from clio_agent.gact.external_agents.types import ExternalAgentError
from clio_agent.gact.message_marks import saved_message_marks
from clio_agent.gact.metrics_counters import conversation_count
from clio_agent.gact.session_store import _delete_session_messages


def archive_continuation(app: Any, sid: str, pending: dict[str, Any]) -> str:
    """Use the existing branch store, without starting a second agent on this worktree."""
    store = app.state.sessions
    source = store.get(sid)
    identity = uuid4().hex
    archive = store.create(
        workspace_id=source.workspace_id,
        parent_session_id=sid,
        title=f"{source.title} (archived continuation)",
        creation_id=identity,
        creation_digest=sha256(identity.encode()).hexdigest(),
        defer_initialization=True,
        metadata={
            "session_kind": "branch",
            "peer_continuation": dict(pending),
            "message_marks": saved_message_marks(source.metadata),
            "last_rollback": source.metadata.get("last_rollback"),
        },
    )
    try:
        count = copy_conversation(app, sid, archive.id)
        store.update(archive.id, message_count=count, archived=True)
    except BaseException:
        _delete_session_messages(app, archive.id)
        store.delete(archive.id)
        raise
    return archive.id


def recover_transcript(app: Any, sid: str, pending: dict[str, Any]) -> None:
    """Restore only this session's continuation, retaining newer failure notifications."""
    store = app.state.sessions
    archive = store.get(pending["archive_id"])
    if (
        not archive
        or archive.parent_session_id != sid
        or not archive.archived
        or archive.metadata.get("peer_continuation")
        != {key: value for key, value in pending.items() if key != "archive_id"}
    ):
        raise ExternalAgentError(
            "Recovery archive unavailable", reason="checkpoint_archive_missing"
        )
    saved = stored_messages(app, archive.id)
    if len(saved) != archive.message_count or not any(m.id == pending["message_id"] for m in saved):
        raise ExternalAgentError("Incomplete recovery archive", reason="checkpoint_archive_changed")
    original = {m.id for m in saved}
    rows = [m.model_copy(deep=True, update={"session_id": sid}) for m in saved]
    rows.extend(m for m in stored_messages(app, sid) if m.id not in original)
    app.state.gact_deps.replace_session_messages(app, sid, rows)
    store.update(
        sid,
        message_count=conversation_count(rows),
        metadata_patch={
            "last_rollback": archive.metadata.get("last_rollback"),
            "message_marks": saved_message_marks(archive.metadata),
        },
    )
