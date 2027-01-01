"""Session projections for GACT 0.3."""

from __future__ import annotations

from typing import Any, Mapping

from clio_agent.gact.conversation_origin import (
    FORK_ORIGIN_KEY,
    saved_delegation_origin,
    saved_fork_origin,
)
from clio_agent.gact.message_marks import MARKS_KEY, saved_message_marks
from clio_agent.gact.protocol.v3 import utcnow_iso
from clio_agent.gact.session_defaults import session_effort
from clio_agent.gact.session_kind import session_kind
from clio_agent.plugins.modes import normalize_conversation_mode

_SESSION_STATE = {
    "idle": "completed",
    "running": "running",
    "stopping": "stopping",
    "waiting_permission": "waiting_permission",
    "waiting_user": "waiting_user",
    "error": "failed",
    "cancelled": "cancelled",
}


def session_to_v3(session: Any) -> dict[str, Any]:
    """Project the 0.2 session record into the normalized 0.3 shape."""

    model = getattr(session, "model", {})
    if not isinstance(model, Mapping):
        model = {}
    metadata = getattr(session, "metadata", {})
    if not isinstance(metadata, Mapping):
        metadata = {}
    agent = getattr(session, "agent", {})
    if isinstance(agent, Mapping):
        agent_id = agent.get("id")
    else:
        agent_id = getattr(agent, "id", "")
    status = str(getattr(session, "status", "") or "idle")
    message_count = max(0, int(getattr(session, "message_count", 0) or 0))
    row: dict[str, Any] = {
        "id": str(getattr(session, "id", "") or ""),
        "workspace_id": str(getattr(session, "workspace_id", "") or ""),
        "title": str(getattr(session, "title", "") or "Untitled session"),
        "state": _SESSION_STATE.get(status, "interrupted"),
        "created_at": str(getattr(session, "created_at", "") or utcnow_iso()),
        "updated_at": str(getattr(session, "updated_at", "") or utcnow_iso()),
        "last_interaction_at": str(
            getattr(session, "last_interaction_at", "")
            or getattr(session, "created_at", "")
            or utcnow_iso()
        ),
        "message_count": message_count,
        "pinned": bool(metadata.get("pinned", False)),
        "archived": bool(getattr(session, "archived", False)),
        "session_kind": session_kind(session),
    }
    # Usage rollup — absent (not even null) until the session has actually
    # exchanged a message, matching this projection's missing-vs-null
    # convention. Once populated, cost_usd is null (not 0.0) whenever no turn
    # ever produced a real cost source (provider report or price-table match)
    # — see SessionRecord.cost_known / turn_usage.roll_up_usage. A client must
    # not read null as "free"; it means "unknown."
    if message_count:
        row["tokens_input"] = max(0, int(getattr(session, "tokens_input", 0) or 0))
        row["tokens_output"] = max(0, int(getattr(session, "tokens_output", 0) or 0))
        row["cost_usd"] = (
            float(getattr(session, "cost_usd", 0.0) or 0.0)
            if bool(getattr(session, "cost_known", False))
            else None
        )
    optional = {
        "provider_id": model.get("provider_id"),
        "model_id": model.get("model_id"),
        "model_transport": model.get("variant"),
        "effort": session_effort(metadata),
        "branch": metadata.get("branch") or metadata.get("git_branch"),
        "parent_session_id": getattr(session, "parent_session_id", ""),
        "agent_id": agent_id,
        "agent_ref": metadata.get("agent_ref"),
        "agent_resolution": metadata.get("agent_resolution"),
    }
    row.update({key: str(value) for key, value in optional.items() if value})
    row.update(
        {
            "mode": str(getattr(session, "mode", "edit") or "edit"),
            "conversation_mode": normalize_conversation_mode(
                getattr(session, "conversation_mode", None)
            ),
            "edit_mode": str(getattr(session, "edit_mode", "diff") or "diff"),
            "routing_mode": str(getattr(session, "routing_mode", "auto") or "auto"),
            "approval_mode": str(getattr(session, "approval_mode", "ask") or "ask"),
        }
    )
    # Explicitly project public navigation state; keep unrelated metadata private.
    public_metadata: dict[str, Any] = {}
    peer = metadata.get("external_agent")
    if isinstance(peer, Mapping) and peer.get("id"):
        public_peer = {
            key: peer[key]
            for key in (
                "id",
                "plugin_id",
                "marketplace",
                "protocol",
                "worktree_path",
                "branch",
                "base_branch",
                "repo_root",
            )
            if isinstance(peer.get(key), str)
        }
        public_peer["checkpoints"] = peer.get("checkpoints") is True
        pending = peer.get("pending_rewind")
        if isinstance(pending, Mapping) and isinstance(pending.get("message_id"), str):
            public_peer["pending_rewind"] = {"message_id": pending["message_id"]}
        public_metadata["external_agent"] = public_peer
    if "composer_queue_paused" in metadata or status == "cancelled":
        public_metadata["composer_queue_paused"] = bool(metadata.get("composer_queue_paused", True))
    if MARKS_KEY in metadata:
        public_metadata[MARKS_KEY] = saved_message_marks(metadata)
    # The composer greys out and shows the quarantine card from this record.
    quarantine = metadata.get("spotter_quarantine")
    if isinstance(quarantine, Mapping) and quarantine.get("status") == "active":
        public_metadata["spotter_quarantine"] = dict(quarantine)
    origin = saved_fork_origin(metadata)
    if origin and origin["session_id"] == getattr(session, "parent_session_id", ""):
        public_metadata[FORK_ORIGIN_KEY] = origin
    if row["session_kind"] == "agent":
        delegation = saved_delegation_origin(
            metadata, session_id=row["id"], parent_session_id=str(optional["parent_session_id"])
        )
        if delegation:
            public_metadata["delegation_origin"] = delegation
    # A session whose own work is a flow (a script's run_flow) shows its runs' railroad.
    own_flow = metadata.get("agent_flow")
    if (
        isinstance(own_flow, Mapping)
        and own_flow.get("id")
        and not {"input", "depth"} & own_flow.keys()
    ):
        options = own_flow.get("options")
        public_metadata["agent_flow"] = {
            "id": str(own_flow["id"]),
            "options": dict(options) if isinstance(options, Mapping) else {},
        }
    if public_metadata:
        row["metadata"] = public_metadata
    return row
