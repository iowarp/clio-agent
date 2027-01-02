"""Asks once before the agent's programs run where the fence cannot close the person's sign-ins.

:mod:`clio_agent.runtime.workspace_limits` says where that is, in which words, and keeps every
program of the workspace from starting until the answer. The question comes at the start of a
turn, before its hooks, servers and agent, and again before a command where something new came up.
A yes is kept for the workspace as a row among the permission rules, which the person can remove.
After a no none of them starts there, and the conversation is not asked again.

Where CLIO's own secrets would be open no yes lets a program start. A command that meets that waits
too (:func:`settle`): the card has what the person can do about it, and its yes is "try again",
which looks at the workspace and the sandbox anew and lets the same call go on once nothing is open.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from clio.settings import UnattendedTrust
from clio_agent.gact import unattended, unattended_trust
from clio_agent.gact.gate_decision import GateDecision
from clio_agent.gact.shared_question import Asking, ask_once
from clio_agent.runtime import read_rules, sandbox, workspace_limits
from clio_agent.runtime.workspace_limits import Limits

logger = logging.getLogger(__name__)

__all__ = ["SECRETS_TOOL", "TOOL", "ask", "refused", "settle"]

#: The permission row's tool name, and the scope of its consent.
TOOL = "workspace_beside_sign_ins"
#: The same for a command that CLIO's own secrets would be open to.
SECRETS_TOOL = "stored_secrets_open"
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
    alone = unattended.is_unattended(app, session_id)
    answer = _alone(app, session_id, workspace) if alone else None
    if answer is None:
        found = Limits()

        def put(asking: Asking) -> bool | None:
            nonlocal found
            found = workspace_limits.unanswered(workspace) or Limits()
            return _put(app, session, workspace, found, asking)

        # A run without a person asks whoever started it, and never shares somebody else's card.
        answer = ask_once(
            app,
            (TOOL, workspace, key[0] if alone else ""),
            cancelled,
            settled=lambda: True if workspace_limits.unanswered(workspace) is None else None,
            put=put,
            keep=lambda yes: _keep(app, session, workspace, found) if yes else None,
        )
    if answer is False:
        _refused(app).add(key)
    return answer is True


def settle(
    app: Any,
    session_id: str,
    name: str,
    arguments: Mapping[str, Any],
    cancelled: threading.Event | None = None,
) -> GateDecision | None:
    """Ask what has to be asked before a command of this conversation runs.

    Args:
        app: The app.
        session_id: The conversation.
        name: The tool that would run it.
        arguments: The call's own, for the card.
        cancelled: The turn's own end, which takes the question back.

    Returns:
        The refusal; ``None`` when the command may go on.
    """
    again, held = False, {"tool_name": name, "input": dict(arguments)}
    while not ask(app, session_id, cancelled):
        session = app.state.sessions.get(session_id)
        workspace = _root_of(app, session)
        if workspace_limits.refusal(workspace) is None:
            return refused(app, session_id)
        if not _try_again(app, session, workspace, held, again, cancelled):
            return refused(app, session_id)
        again = True
    return None


def _try_again(
    app: Any,
    session: Any,
    workspace: str,
    held: Mapping[str, Any],
    again: bool,
    cancelled: threading.Event | None,
) -> bool:
    """Whether the person did something about CLIO's open secrets and wants the call tried anew."""
    key = (session.id, f"{SECRETS_TOOL}:{workspace}")
    if key in _refused(app) or unattended.is_unattended(app, session.id):
        return False  # nobody is there to do it

    def put(asking: Asking) -> bool | None:
        from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - import cycle

        why = workspace_limits.refusal(workspace)
        if why is None:
            return True
        card = {
            "kind": "native",
            "permission_title": "Not run: CLIO's own secrets would be open here",
            "held_call": held,  # the row stays the call's own, and the card has its command
            "summary": str(why),
            "answers": ["allow", "deny"],
            "consent": {"scope": SECRETS_TOOL, "again": again, **why.facts},
            "trust_question": True,
        }
        answer = gate._ask_person(  # noqa: SLF001 - CLIO's one way to ask a person
            app,
            session.id,
            SECRETS_TOOL,
            {"workspace": workspace},
            asking.card(card),
            workspace,
            gate.script_grants.approval_mode(session),
            "ask",
            asking,
        )
        if answer == "allow":
            return True
        return None if getattr(answer, "outcome", "") == "cancelled" else False

    answer = ask_once(
        app,
        (SECRETS_TOOL, workspace, ""),
        cancelled,
        settled=lambda: True if workspace_limits.refusal(workspace) is None else None,
        put=put,
        keep=lambda yes: _look_again(app, workspace) if yes else None,
    )
    if answer is False:
        _refused(app).add(key)
    return answer is True


def _look_again(app: Any, workspace: str) -> None:
    """Read anew which sandbox this computer has, where nothing else closed the secrets.

    The person may have installed the stronger one, or changed the setting that was in its way.
    """
    if workspace_limits.refusal(workspace) is None:
        return
    before = sandbox.current_state()
    app.state.sandbox = after = sandbox.reresolve_after_setup()
    if before is not None and before.mechanism != after.mechanism:
        logger.info(
            "reason=sandbox_changed_by_person before=%s now=%s", before.mechanism, after.mechanism
        )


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
    # The agent reads the message; the person's app writes its own from the facts.
    boundary = {"kind": reason, "confidence": "confirmed", "message": "", "facts": facts}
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


def _said(found: Limits) -> str:
    return " ".join([_LEAD, *found.told(), _TAIL])


def _alone(app: Any, session_id: str, workspace: str) -> bool | None:
    """The answer the run's own setting gives; ``None``: it asks."""
    found = workspace_limits.unanswered(workspace)
    if found is None:
        return True
    about = unattended_trust.TrustQuestion(
        unattended_trust.TrustAbout.file,
        subject=", ".join(found.subjects),
        question=_said(found),
    )
    setting = unattended_trust.answer_alone(app, session_id, about)
    if setting is UnattendedTrust.accept:
        workspace_limits.allow_for_now(workspace, found.subjects)
        return True
    return False if setting is UnattendedTrust.refuse else None


def _put(app: Any, session: Any, workspace: str, found: Limits, asking: Asking) -> bool | None:
    """Show the card; ``None``: it ended first, and nobody said anything here."""
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - import cycle

    card = {
        "kind": "native",
        "permission_title": _TITLE,
        "summary": _said(found),
        "answers": ["allow", "deny"],
        "consent": {"scope": TOOL, "lasting": True, **found.facts()},
        "trust_question": True,
    }
    answer = gate._ask_person(  # noqa: SLF001 - CLIO's one way to ask a person
        app,
        session.id,
        TOOL,
        {"workspace": workspace},
        asking.card(card),
        workspace,
        gate.script_grants.approval_mode(session),
        "ask",
        asking,
    )
    if answer == "allow":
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
