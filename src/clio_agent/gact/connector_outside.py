"""The person's one question before a connector's server may run outside CLIO's sandbox, and
before it may run beside the agent's commands with a key.

A connector entry that declares ``outside_sandbox`` (its server starts a desktop app or a
user-scope installer, :mod:`clio_agent.connectors.outside_sandbox`) is asked about here,
in two kinds of place. Proactively, when a person turns the connector on from a
conversation (the offer's Add, a needs card, a setup card), before its server first starts
for that (:func:`ask_in_conversation`). Reactively, when its server could not start inside
the sandbox and nobody decided, the next time the agent touches the connector
(:func:`ask_after_failed_start`, from its offer). Last, in
:func:`permission_gate._make_permission_gate`, at the first call of one of its
tools under an active fence: before that call reaches the server, so before the server
can start anything fenced; this is the net for a connector turned on in Settings >
Extensions with no conversation. Only a person answers it, whatever the approval mode, the
person's rules or the AI reviewer would do, and only allow or deny. The answer is about
where the server runs, not about the call, which then goes through the gate's other
layers as before. An allow restarts the connector's server outside the sandbox in every
resident fleet, so this very call already reaches the unfenced server. Nothing is asked
in an unattended run, when a rule or the mode denies the call, or when the question ends
with the turn: the server stays fenced and the question comes again next time.

The second question is for Windows without its newer sandbox, where a server that no container of
its own can run is given its key beside the agent's commands
(:mod:`clio_agent.connectors.shared_sandbox`). It comes at the same places, and for a connector
turned on with no conversation before the agent of a message has its tools
(:func:`ask_to_share`). Without a yes that server does not start.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping
from types import ModuleType
from typing import TYPE_CHECKING, Any, Literal

from clio.settings import UnattendedTrust
from clio_agent.connectors import outside_sandbox, shared_sandbox
from clio_agent.errors import ClioError
from clio_agent.runtime import trace

if TYPE_CHECKING:
    from fastapi import FastAPI

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock(connector: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(connector, threading.Lock())


def _mounted(app: "FastAPI", connector: str) -> list[tuple[str, Any, str, Any]]:
    """``(root, executor, namespace, spec)`` for every resident fleet that runs ``connector``."""

    from clio_agent.gact.connector_rebind import _executors  # noqa: PLC0415

    agent = getattr(app.state, "agent", None)
    found: list[tuple[str, Any, str, Any]] = []
    if agent is None:
        return found
    for root, executor in _executors(agent):
        if getattr(executor, "closed", False) or getattr(executor, "_closed", False):
            continue
        specs = getattr(executor, "_clio_namespace_specs", None)
        if not isinstance(specs, dict):
            continue
        for namespace, spec in list(specs.items()):
            if (getattr(spec, "connector", "") or "") == connector:
                found.append((root, executor, namespace, spec))
    return found


def connector_of(app: "FastAPI", name: str) -> str:
    """The connector whose server serves tool ``name`` ("" for none)."""

    from clio_agent.gact.connector_rebind import _executors  # noqa: PLC0415
    from clio_agent.tools.gateway import _namespace_of  # noqa: PLC0415

    namespace = _namespace_of(name)
    agent = getattr(app.state, "agent", None)
    for _root, executor in _executors(agent) if agent is not None else ():
        specs = getattr(executor, "_clio_namespace_specs", None)
        spec = specs.get(namespace) if isinstance(specs, dict) else None
        if spec is not None:
            return str(getattr(spec, "connector", "") or "")
    return ""


def restart_servers(app: "FastAPI", connector: str, reason: str) -> int:
    """Start the connector's server again, under its current decision, in every fleet."""

    from clio_agent.gact.connector_rebind import _install  # noqa: PLC0415

    mounted = _mounted(app, connector)
    for root, executor, namespace, spec in mounted:
        _install(executor, namespace, spec, root)
    trace.event(
        "TOOLS",
        "connector_outside_sandbox_restart connector=%s reason=%s fleets=%d",
        connector,
        reason,
        len(mounted),
    )
    return len(mounted)


#: What the question is asked at: a tool call (``None``), a person turning the connector
#: on in a conversation, or a start inside the sandbox that failed.
Moment = Literal["turn_on", "failed_start"]
#: The permission row's tool name for a question that has no tool call: the connector's
#: server itself is what the card is about (its input names the connector).
SERVER_SUBJECT = "connector_server"

#: The scope of each question's consent, by the field its answer is kept in.
_SCOPES = {
    outside_sandbox.FIELD: "connector_outside_sandbox",
    shared_sandbox.FIELD: "connector_shared_sign_in",
}

_LEAD: dict[str, str] = {
    "turn_on": "{title} is about to start. ",
    "failed_start": "{title}'s server could not start inside CLIO's sandbox. ",
}


def _title(connector: str) -> str:
    from clio_agent.connectors import state  # noqa: PLC0415

    return str(getattr(state.all_entries().get(connector), "name", "") or connector)


def card_summary(connector: str, moment: Moment | None = None) -> str:
    """The question: what running outside the sandbox means for this connector.

    At a tool call it stands alone. At turn-on or after a failed start, one sentence
    first says why it is asked now, so it reads after the card that turned the
    connector on.
    """

    title = _title(connector)
    lead = _LEAD[moment].format(title=title) if moment else ""
    return (
        f"{lead}Let {title}'s server run outside CLIO's sandbox? "
        f"{outside_sandbox.declared(connector)} "
        "Outside the sandbox it can read and write anything your account can, for every "
        "conversation, until you take this back on the connector."
    )[:500]


#: Typed reason of the notice an unattended run's tool call carries: the server stays
#: inside the sandbox because nobody has allowed it outside.
FENCED_NO_DECISION = "connector_server_in_sandbox_unattended"


def fenced_notice(app: "FastAPI", name: str) -> str:
    """What the agent is told when a script run calls a tool of a connector whose server
    declares ``outside_sandbox`` and no person has decided: it runs inside the sandbox.

    ``""`` when the server is not in that situation. The typed reason is traced.
    """

    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - avoid import cycle
    from clio_agent.gact import unattended  # noqa: PLC0415
    from clio_agent.runtime import sandbox  # noqa: PLC0415

    if not sandbox.fence_enforced():
        return ""
    connector = connector_of(app, name)
    if not connector or not outside_sandbox.declared(connector):
        return ""
    if outside_sandbox.decision(connector) is not None:
        return ""
    sid, _current = gate._resolve_tool_session(app)
    if not sid or not unattended.is_unattended(app, sid):
        return ""
    trace.event("TOOLS", "%s connector=%s tool=%s", FENCED_NO_DECISION, connector, name)
    return (
        f"This server runs inside CLIO's sandbox: it declares that it needs to run outside "
        f"it ({outside_sandbox.declared(connector)}), and this run was started from a script "
        "with nobody to allow that, so no person has. What it needs outside the sandbox "
        "will fail. A person is asked once, the first time they use this connector in "
        "a conversation, and the answer is kept for later runs. "
        f"(reason: {FENCED_NO_DECISION})"
    )


def ask_if_needed(
    app: "FastAPI", name: str, args: Mapping[str, Any], context: Mapping[str, Any] | None
) -> None:
    """Put the question to the person when tool ``name``'s connector needs it, once."""

    from clio_agent.runtime import sandbox  # noqa: PLC0415

    if not sandbox.fence_enforced():
        return  # nothing to leave: every server already runs unconfined
    connector = connector_of(app, name)
    if not connector or not outside_sandbox.declared(connector):
        return
    if outside_sandbox.decision(connector) is not None:
        return
    with _lock(connector):
        if outside_sandbox.decision(connector) is not None:
            return
        try:
            _ask(app, connector, name, args, context)
        except (ClioError, OSError, RuntimeError, ValueError) as exc:  # stays fenced; call goes on
            trace.event(
                "TOOLS",
                "connector_outside_sandbox_ask_failed connector=%s reason=%s",
                connector,
                type(exc).__name__,
            )


def _ask(
    app: "FastAPI",
    connector: str,
    name: str,
    args: Mapping[str, Any],
    context: Mapping[str, Any] | None,
) -> None:
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - avoid import cycle
    from clio_agent.gact import unattended  # noqa: PLC0415

    sid, current = gate._resolve_tool_session(app)
    if not sid or unattended.is_unattended(app, sid):
        return  # nobody to ask: the server stays fenced
    mode = gate.policy_mode(current)
    policy_action, _message = gate._policy_detail_for_tool(
        app, session_id=sid, session=current, tool_name=name, args=args, mode=mode
    )
    if policy_action == "deny":
        return  # the call itself is refused by the gate's other layers
    _put_question(app, sid, current, connector, name, args, context, card_summary(connector))


def _put_question(
    app: "FastAPI",
    sid: str,
    current: Any,
    connector: str,
    name: str,
    args: Mapping[str, Any],
    context: Mapping[str, Any] | None,
    summary: str,
    *,
    about: ModuleType = outside_sandbox,
) -> Literal["allow", "deny"] | None:
    """Show the lasting permission card and keep the answer in ``about``, the module of what is
    asked; ``None`` when the question ended with the turn (asked again next time)."""

    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - avoid import cycle

    cancelled = gate.question_cancel_token(app, sid)
    card = {
        **(context or {}),
        "kind": "native",
        "summary": summary,
        "answers": ["allow", "deny"],
        # An allow is kept for the connector, not used once: the card words it so.
        "consent": {"scope": _SCOPES[about.FIELD], "connector": connector, "lasting": True},
    }
    from clio_agent.gact.connectors_service import (  # noqa: PLC0415 - import cycle
        forget_check,
        publish_changed,
    )

    decision = gate._ask_person(
        app,
        sid,
        name,
        args,
        card,
        gate.action_subject(name, args),
        gate.script_grants.approval_mode(current),
        "ask",
        cancelled,
    )
    if cancelled is not None and cancelled.is_set():
        return None  # the question ended with the turn: asked again next time
    value: Literal["allow", "deny"] = "allow" if decision == "allow" else "deny"
    about.record(connector, value)
    trace.event(
        "TOOLS", "%s_decided connector=%s decision=%s", _SCOPES[about.FIELD], connector, value
    )
    if value == "allow":
        restart_servers(app, connector, f"{about.FIELD}_allowed")
        forget_check(app, connector)  # it may have failed for want of this answer
    publish_changed(app, connector, [sid])
    return value


def ask_in_conversation(
    app: "FastAPI", session_id: str, connector: str, moment: Moment
) -> Literal["allow", "deny"] | None:
    """Put the questions about where the connector's server runs to the person of conversation
    ``session_id`` with no tool call: when they turn the connector on there (``turn_on``,
    before its server first starts for that) or when its server could not start inside the
    sandbox (``failed_start``).

    Blocking: run it off the event loop. ``None`` when nothing was asked (nothing to ask, a
    decision saved, no fence, a script run, no such conversation) or the question ended
    with the turn; otherwise the person's last answer, kept and, for an allow, already applied
    (the server restarted).
    """

    from clio_agent.gact import unattended  # noqa: PLC0415
    from clio_agent.runtime import sandbox  # noqa: PLC0415

    sessions = getattr(app.state, "sessions", None)
    current = sessions.get(session_id) if sessions is not None and session_id else None
    if current is None or not sandbox.fence_enforced():
        return None
    answer: Literal["allow", "deny"] | None = None
    # With nobody to ask, the server stays fenced.
    if outside_sandbox.declared(connector) and not unattended.is_unattended(app, session_id):
        with _lock(connector):
            if outside_sandbox.decision(connector) is None:
                summary = card_summary(connector, moment)
                answer = _ask_about(app, session_id, current, connector, summary, outside_sandbox)
    return ask_to_share(app, session_id, connector, again=moment == "turn_on") or answer


def _ask_about(
    app: "FastAPI", sid: str, current: Any, connector: str, summary: str, about: ModuleType
) -> Literal["allow", "deny"] | None:
    subject = {"connector": connector}
    try:
        return _put_question(
            app, sid, current, connector, SERVER_SUBJECT, subject, None, summary, about=about
        )
    except (ClioError, OSError, RuntimeError, ValueError) as exc:  # stays as it is
        trace.event(
            "TOOLS",
            "%s_ask_failed connector=%s reason=%s",
            _SCOPES[about.FIELD],
            connector,
            type(exc).__name__,
        )
        return None


def ask_to_share(
    app: "FastAPI", session_id: str, connector: str, *, again: bool = False
) -> Literal["allow", "deny"] | None:
    """Ask whether the connector's server may have its key beside the agent's commands, where it
    would and nobody answered yet. ``again``: a no before is asked about once more, since the
    person is turning the connector on."""

    from clio_agent.gact import unattended_trust  # noqa: PLC0415

    current = app.state.sessions.get(session_id)
    with _lock(connector):
        if current is None or not shared_sandbox.needed(connector):
            return None
        if shared_sandbox.decision(connector) == "deny" and not again:
            return None
        title = _title(connector)
        question = f"Let {title}'s server run beside the agent's commands with its key?"
        alone = unattended_trust.answer_alone(
            app,
            session_id,
            unattended_trust.TrustQuestion(
                unattended_trust.TrustAbout.own_access, subject=connector, question=question
            ),
        )
        if alone is UnattendedTrust.accept:
            shared_sandbox.allow_for_now(connector)
            return "allow"
        if alone is UnattendedTrust.refuse:
            return "deny"
        summary = (
            f"{question} It does not run in a container of its own on this computer. While it "
            "runs, the agent's commands and plugins' programs that run there can read the key. "
            "Without your yes it does not start."
        )
        return _ask_about(app, session_id, current, connector, summary, shared_sandbox)


async def ask_after_failed_start(app: "FastAPI", session_id: str, found: Any) -> bool:
    """A connector whose server did not start (its state reads unreachable) and for which
    no decision is saved: ask now, and after an allow check it again outside the sandbox.

    The place a conversation can act on it with no tool call (none was listed, so none will
    be called) is the next time the agent touches the connector: its offer. ``True`` when
    the person allowed it and the server was checked again.
    """

    from clio_agent.connectors import state  # noqa: PLC0415
    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact.connector_values import (  # noqa: PLC0415
        session_choice,
        session_row,
    )

    undecided = outside_sandbox.declared(found.id) and outside_sandbox.decision(found.id) is None
    if not undecided and not await asyncio.to_thread(shared_sandbox.needed, found.id):
        return False
    if not state.choice(found.id).enabled or not session_id:
        return False
    row = await asyncio.to_thread(session_row, app, session_id, found)
    if (row.get("state") or {}).get("status") != "unreachable":
        return False
    answer = await asyncio.to_thread(ask_in_conversation, app, session_id, found.id, "failed_start")
    if answer != "allow":
        return False
    await service.probe(app, found, session_choice(app, session_id, found), force=True)
    return True
