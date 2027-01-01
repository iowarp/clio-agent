"""Asks once before the agent's programs run where the fence cannot close the person's sign-ins.

:mod:`clio_agent.runtime.workspace_limits` says where that is, in which words, and keeps every
program of the workspace from starting until the answer. The question comes at the start of a
turn, before its hooks, servers and agent, and again before a command where something new came up.
A yes is kept for the workspace as a row among the permission rules, which the person can remove.
After a no none of them starts there, and the conversation is not asked again.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio.settings import UnattendedTrust
from clio_agent.gact import unattended, unattended_trust
from clio_agent.gact.gate_decision import GateDecision
from clio_agent.gact.shared_question import ask_once
from clio_agent.runtime import read_rules, workspace_limits

if TYPE_CHECKING:
    from clio_agent.runtime.workspace_limits import Limits

__all__ = ["TOOL", "ask", "refused"]

#: The permission row's tool name, and the scope of its consent.
TOOL = "workspace_beside_sign_ins"
_TITLE = "Run programs beside your sign-ins in this workspace"
_LEAD = (
    "In this workspace CLIO's sandbox cannot keep everything of yours closed to what the agent "
    "starts: commands, scripts, servers, hooks and plugins."
)
_TAIL = "With a no, none of them runs here."


def ask(app: Any, session_id: str, cancelled: threading.Event | None = None) -> bool:
    """Whether the programs of this conversation's workspace may start; asks where nobody said.
    Nobody is asked where no yes would let them (:func:`.workspace_limits.refusal`).

    Args:
        app: The app.
        session_id: The conversation.
        cancelled: The turn's own end, which takes the question back.
    """
    session = app.state.sessions.get(session_id) if app is not None and session_id else None
    workspace = _root_of(app, session)
    if not workspace or workspace_limits.unanswered(workspace) is None:
        return workspace_limits.refusal(workspace) is None if workspace else True
    if workspace_limits.refusal(workspace):
        return False
    root = unattended.run_root(app, session_id)
    key = (root.id if root is not None else session_id, workspace)
    if key in _refused(app):
        return False
    ended = cancelled or threading.Event()

    def put() -> bool | None:
        found = workspace_limits.unanswered(workspace)  # answered meanwhile, it may be
        return True if found is None else _answer(app, session, workspace, found, ended)

    # A run without a person has an answer of its own, and never waits for somebody else's.
    asked_by = key[0] if unattended.is_unattended(app, session_id) else ""
    answer = ask_once((TOOL, workspace, asked_by), put, session_id, ended)
    if answer is False:
        _refused(app).add(key)
    return answer is True


def refused(app: Any, session_id: str) -> GateDecision:
    """The refusal of a command that did not run: what the agent reads, and for the person the
    facts of it, as the sandbox's other results carry theirs (``boundary``)."""
    workspace = _root_of(app, app.state.sessions.get(session_id))
    why = workspace_limits.refusal(workspace)
    if why is not None:
        said = f"{why} Tell the person; do not look for another way to run it."
        return _denied(said, why.reason, why.facts, "CLIO's own secrets would be open to it")
    found = workspace_limits.unanswered(workspace) or workspace_limits.Limits()
    said = (
        "The person did not allow programs to run in this workspace, so this did not. "
        f"{' '.join(found.told())} Do not look for another way to run it. Go on with the file "
        f"tools, or say what would need a command. reason={workspace_limits.REASON_NOT_ANSWERED}"
    )
    return _denied(said, workspace_limits.REASON_NOT_ANSWERED, found.facts())


def _denied(message: str, reason: str, facts: dict[str, Any], by: str = "") -> GateDecision:
    boundary = {"kind": reason, "confidence": "confirmed", "message": message, "facts": facts}
    return GateDecision.deny(message, by, reason=reason, boundary=boundary)


def _root_of(app: Any, session: Any) -> str:
    row = app.state.workspaces.get(getattr(session, "workspace_id", "")) if session else None
    alone = (getattr(session, "metadata", None) or {}).get("cwd")  # of an external agent's
    return str(getattr(row, "root_path", "") or alone or "")


def _refused(app: Any) -> set[tuple[str, str]]:
    found = getattr(app.state, "workspace_limits_refused", None)
    if found is None:
        found = app.state.workspace_limits_refused = set()
    return found  # type: ignore[no-any-return]


def _answer(
    app: Any, session: Any, workspace: str, found: Limits, cancelled: threading.Event
) -> bool | None:
    """The answer, kept; ``None``: the turn ended first, and nobody said anything."""
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - import cycle

    words = " ".join([_LEAD, *found.told(), _TAIL])
    if unattended.is_unattended(app, session.id):
        about = unattended_trust.TrustQuestion(
            unattended_trust.TrustAbout.file, subject=", ".join(found.subjects), question=words
        )
        alone = unattended_trust.answer_alone(app, session.id, about)
        if alone is UnattendedTrust.accept:
            workspace_limits.allow_for_now(workspace, found.subjects)
            return True
        if alone is UnattendedTrust.refuse:
            return False
    card = {
        "kind": "native",
        "permission_title": _TITLE,
        "summary": words,
        "answers": ["allow", "deny"],
        "consent": {"scope": TOOL, "lasting": True, **found.facts()},
        "trust_question": True,
    }
    answer = gate._ask_person(  # noqa: SLF001 - CLIO's one way to ask a person
        app,
        session.id,
        TOOL,
        {"workspace": workspace},
        card,
        workspace,
        gate.script_grants.approval_mode(session),
        "ask",
        cancelled,
    )
    if answer == "allow":
        _keep(app, session, workspace, found)
        return True
    return None if getattr(answer, "outcome", "") == "cancelled" else False


def _keep(app: Any, session: Any, workspace: str, found: Limits) -> None:
    from clio_agent.gact.runtime.default_read_rules import (  # noqa: PLC0415
        restart_fleets_on_read_change,
    )
    from clio_agent.gact.runtime.grant_resolver import KIND_READ  # noqa: PLC0415
    from clio_agent.gact.runtime.permission_policies import (  # noqa: PLC0415
        _appended,
        _flush_permission_policies,
    )

    before = list(app.state.permission_policies)
    _appended(
        app,
        {
            "kind": KIND_READ,
            "scope": "workspace",
            "scope_id": session.workspace_id,
            "path_pattern": read_rules.BESIDE_SIGN_INS,
            "action": "allow",
            "metadata": {
                read_rules.WORKSPACE_ROOT: str(Path(workspace).expanduser().resolve()),
                read_rules.BESIDE_KEY: list(found.subjects),
                "reason": "programs run here though the sandbox cannot close what it names",
            },
        },
    )
    _flush_permission_policies(app)
    restart_fleets_on_read_change(app, before, app.state.permission_policies)
