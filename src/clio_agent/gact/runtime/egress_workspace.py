"""The workspace facts the egress gate reads: its opt-in flags, reason codes and lookups.

:mod:`clio_agent.gact.runtime.grants` owns the gate itself (policy, prompts, holds); this
module holds what it consults about a workspace — whether it opts into deny mode or the write
gate, which workspace contains a child's root, and which session a workspace-scoped record is
attributed to — plus the typed reasons a blocked egress is recorded with.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from clio_agent.errors import ClioError
from clio_agent.runtime.net_refusals import EgressDenial

if TYPE_CHECKING:
    from fastapi import FastAPI

#: Deny-mode flag key on the workspace ``config`` (opt-in per workspace; config/state, not env).
DENY_MODE_CONFIG_KEY = "network_deny_mode"
#: Write-gate flag key on the workspace ``config`` (opt-in, DEFAULT OFF — N2). When set, a
#: WRITE-SHAPED egress to an un-granted host escalates to a human ask; reads/opaque CONNECTs stay open.
NETWORK_WRITE_GATE_CONFIG_KEY = "network_write_gate"
#: The plain-HTTP request verbs clio classifies as WRITE-SHAPED (N2). A CONNECT tunnel carries
#: ``method=""`` (opaque) so it is NEVER write-shaped — clio never over-claims a write-gate on it.
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Typed deny reasons recorded on the trace when a deny-mode egress is blocked (no silent
#: fallback — every boundary denial reaches the trace via ``grants._record_egress_denied``).
REASON_EGRESS_POLICY_DENY = "policy_deny"
REASON_EGRESS_TIMEOUT = "egress_gate_timeout"
REASON_EGRESS_PROMPT_CAP = "egress_gate_prompt_cap_reached"
REASON_EGRESS_STORE_UNRESOLVED = "egress_gate_store_unresolved"
REASON_EGRESS_DECISION_ERROR = "egress_gate_decision_error"
REASON_EGRESS_PROMPT_UNWRITABLE = "egress_gate_prompt_unwritable"
REASON_EGRESS_DENIED_THIS_TURN = "egress_denied_this_turn"
#: The program closed its connection while its ask waited, so nobody waits on the answer.
REASON_EGRESS_CLIENT_GONE = "egress_client_gone"
#: N2 write-gate typed reasons (never a silent path). A write-gate decision that RAISES fails
#: CLOSED (deny) for a write-shaped egress — a wiring bug must not silently allow a write; a
#: matching ``deny`` host policy on a write is recorded distinctly from the deny-mode read deny.
REASON_EGRESS_WRITE_GATE_ERROR = "egress_write_gate_error"
REASON_EGRESS_WRITE_POLICY_DENY = "write_policy_deny"
#: The person answered the connection's ask with Deny.
REASON_EGRESS_PERSON_DENIED = "person_denied"
#: The conversation that launched the program no longer exists, so its ask goes elsewhere.
REASON_ASK_CONVERSATION_GONE = "egress_origin_conversation_gone"
#: The launching conversation belongs to another workspace than the one gating the egress.
REASON_ASK_OTHER_WORKSPACE = "egress_origin_other_workspace"

logger = logging.getLogger(__name__)


def _record_egress_denied(
    app: "FastAPI",
    workspace_id: str,
    host: str,
    *,
    reason: str,
    rule: str = "",
    session_id: str = "",
) -> EgressDenial:
    """Emit a typed ``permission.resolved`` deny record for a blocked egress; the denial.

    The denial carries ``reason`` and ``rule`` to the chokepoint, which keeps them for the
    refused call's result (:mod:`clio_agent.runtime.net_refusals`). ``session_id`` is the
    conversation the egress's ask went to (``""``: the workspace's newest session).
    """
    try:
        from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415
        from clio_agent.gact.runtime.permission_policies import (  # noqa: PLC0415
            NETWORK_EGRESS_REQUEST_KIND,
        )
        from clio_agent.gact.trace_attribution import workspace_trace_id  # noqa: PLC0415

        session_id = (
            session_id
            or _active_session_for_workspace(app, workspace_id)
            or workspace_trace_id(workspace_id)
        )
        _emit_semantic_event(
            app,
            session_id,
            "permission.resolved",
            status="completed",
            summary=f"network egress to {host} denied ({reason})",
            actor={"role": "runtime", "component": "net-chokepoint"},
            subject={"kind": NETWORK_EGRESS_REQUEST_KIND, "host": host},
            payload={
                "action": "deny",
                "reason": reason,
                "rule": rule,
                "host": host,
                "workspace_id": workspace_id,
            },
            workspace_id=workspace_id,
        )
    except (ClioError, OSError, RuntimeError, ValueError) as exc:  # the denial stands unrecorded
        logger.debug("egress deny record skipped error=%r", exc)
    return EgressDenial(reason, rule)


def host_rule_for(app: "FastAPI", *, workspace_id: str, host: str, port: int) -> str:
    """A person's network rule that denies ``host``, as ``"<pattern> = deny"`` (``""``: none).

    Each row is resolved alone through the one matcher, so the named row is one that
    matches this host, port and workspace and denies it.
    """
    from clio_agent.gact.runtime.grant_resolver import KIND_DOMAIN, resolve  # noqa: PLC0415

    for row in getattr(app.state, "permission_policies", None) or ():
        one = [row]
        if resolve(KIND_DOMAIN, host, policies=one, workspace_id=workspace_id, port=port) == "deny":
            return f"{row.get('host_pattern') or host} = deny"
    return ""


def _active_session_for_workspace(app: "FastAPI", workspace_id: str) -> str:
    """Return a representative live session id for ``workspace_id`` (recency), else ``""``.

    The ``boundary.*`` SSE stream is per-session (``GET /v1/sessions/{sid}/events``), so a
    workspace-scoped grant attributes to the workspace's most-recent session to reach the
    user's live stream. Durable trace + ARC capture the event regardless of attribution.
    """
    sessions = getattr(app.state, "sessions", None)
    if sessions is None:
        return ""
    from clio_agent.gact.session_records import PageQuery  # noqa: PLC0415

    # The newest created session of the workspace, from the index: no row is read.
    ids = sessions.ids(PageQuery(workspace_id=workspace_id, archived=None))
    return ids[0] if ids else ""


def ask_session(
    app: "FastAPI", workspace_id: str, child_id: str, group: str = ""
) -> tuple[str, dict[str, str]]:
    """The session an egress's ask goes to: the root of the conversation whose call caused
    the egress on channel ``child_id`` (in UDP flow ``group``), else of the one that
    launched or drives the channel (:func:`clio_agent.runtime.egress_origin.caused_by`),
    and how it was chosen (``{"via": "flow" | "call" | "channel" | "server" |
    "newest_session", "reason": ..., "candidates": ...}``).

    When that conversation is not known, or no longer exists, the workspace's newest
    session hears it instead, with the typed reason (:func:`note_attribution` logs it).
    """
    from clio_agent.runtime import egress_origin  # noqa: PLC0415

    origin, reason = egress_origin.caused_by(child_id, group)
    if origin is not None:
        sessions = getattr(app.state, "sessions", None)
        reason = REASON_ASK_CONVERSATION_GONE
        for candidate in (origin.root, origin.session):
            row = sessions.get(candidate) if candidate and sessions is not None else None
            if row is None:
                continue
            if workspace_id and getattr(row, "workspace_id", workspace_id) != workspace_id:
                reason = REASON_ASK_OTHER_WORKSPACE  # the ask stays where its rules apply
                continue
            found = {"via": origin.via, "origin_session": origin.session}
            if origin.reason:
                found["reason"] = origin.reason
            if origin.candidates:
                found["candidates"] = ",".join(origin.candidates)
            return candidate, found
    fallback = _active_session_for_workspace(app, workspace_id)
    return fallback, {"via": "newest_session", "reason": reason}


def note_attribution(row: dict[str, Any], attribution: dict[str, str], child_id: str) -> None:
    """Put an ask's attribution on its row; log the typed reason when it was not one call's."""

    row["attribution"] = {**attribution, "child_id": child_id}
    if not attribution.get("reason"):
        return
    if attribution.get("via") == "newest_session":
        logger.warning(
            "egress ask attributed to the newest workspace session reason=%s child=%s session=%s",
            attribution["reason"],
            child_id,
            row.get("session_id"),
        )
    else:
        logger.warning(
            "egress ask attributed without a single causing call reason=%s via=%s child=%s "
            "session=%s candidates=%s",
            attribution["reason"],
            attribution.get("via"),
            child_id,
            row.get("session_id"),
            attribution.get("candidates", ""),
        )


def workspace_deny_mode(app: "FastAPI", workspace_id: str) -> bool:
    """Whether ``workspace_id`` opts into network deny mode (default ALLOW+RECORD, B4)."""
    ws = app.state.workspaces.get(workspace_id) if workspace_id else None
    if ws is None:
        return False
    for source in (getattr(ws, "config", {}) or {}, getattr(ws, "metadata", {}) or {}):
        if bool(source.get(DENY_MODE_CONFIG_KEY)):
            return True
    return False


def workspace_write_gate(app: "FastAPI", workspace_id: str) -> bool:
    """Whether ``workspace_id`` opts into the network WRITE-gate (default OFF — N2).

    Mirrors :func:`workspace_deny_mode`: a per-workspace opt-in flag on ``config``/``metadata``,
    DEFAULT FALSE so this adds the write-gating CAPABILITY without changing the B4 default
    posture or breaking legitimate fleet POSTs. When on, a write-shaped egress to an un-granted
    host is escalated for human permission (see ``grants._write_gate_decision``).
    """
    ws = app.state.workspaces.get(workspace_id) if workspace_id else None
    if ws is None:
        return False
    for source in (getattr(ws, "config", {}) or {}, getattr(ws, "metadata", {}) or {}):
        if bool(source.get(NETWORK_WRITE_GATE_CONFIG_KEY)):
            return True
    return False


def _workspace_id_for_root(app: "FastAPI", workspace_root: str) -> str:
    """Resolve the workspace whose ``root_path`` contains ``workspace_root``.

    Path-BOUNDARY aware (review finding 3): a raw ``startswith`` would let ``/ws`` match
    ``/ws2`` — an adjacent, differently-permissioned workspace. Match only on real path
    containment (equality or ``is_relative_to``). A ``workspaces.list()`` store error is NOT
    swallowed here — it bubbles to ``grants._egress_gate_decision``, which fails CLOSED in deny
    context (never a silent allow on an unevaluable boundary).
    """
    if not workspace_root:
        return ""
    from pathlib import Path  # noqa: PLC0415

    try:
        target = Path(workspace_root).expanduser().resolve(strict=False)
    except OSError:
        target = Path(workspace_root)
    workspaces = getattr(app.state, "workspaces", None)
    if workspaces is None:
        return ""
    for ws in workspaces.list():
        root = str(getattr(ws, "root_path", "") or "")
        if not root:
            continue
        try:
            resolved = Path(root).expanduser().resolve(strict=False)
        except OSError:
            resolved = Path(root)
        if target == resolved or target.is_relative_to(resolved):
            return str(getattr(ws, "id", "") or "")
    return ""
