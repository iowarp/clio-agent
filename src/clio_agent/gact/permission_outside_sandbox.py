"""The permission gate's question for a command to run outside CLIO's sandbox.

A ``shell_bash`` call with ``outside_sandbox`` (:mod:`clio_agent.runtime.sandbox_outside`)
is decided here, first in :func:`permission_gate._make_permission_gate`:
only a person allows it, or their setting for when nobody is there, for exactly that command,
whatever the AI reviewer would do. A question that names its own answers (allow once or deny, never a
standing rule) offers only those (:func:`answer_fields`).

The gate's own helpers stay in :mod:`clio_agent.gact.permission_gate` and are reached
through that module at call time, so this owner module adds no import cycle.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio.settings import UnattendedTrust
from clio_agent.gact import unattended_trust
from clio_agent.gact.code_mode import grants as script_grants
from clio_agent.gact.gate_decision import GateDecision
from clio_agent.gact.runtime import tool_permission_layers as layers
from clio_agent.gact.runtime.permission_actions import STANDARD_ANSWERS
from clio_agent.runtime import sandbox_outside

if TYPE_CHECKING:
    from fastapi import FastAPI


def answer_fields(context: Mapping[str, Any] | None) -> dict[str, Any]:
    """The answers a pending permission row offers, and a run_code script's grant.

    A call from inside a run_code script shows the script and offers its grant. A
    question that names its own answers (a command outside the sandbox: allow once or
    deny, never a standing rule) offers only those. A question whose allow outlasts the
    call (a connector's server outside the sandbox) says so in its ``consent``, which
    the row carries so the card words the allow as kept, not once.
    """
    answers = list((context or {}).get("answers") or STANDARD_ANSWERS)
    fields: dict[str, Any] = {}
    if answers != list(STANDARD_ANSWERS):
        fields["actions"] = answers
    if isinstance(consent := (context or {}).get("consent"), Mapping):
        fields["consent"] = dict(consent)
    if isinstance(hook := (context or {}).get("hook"), Mapping):
        fields["hook"] = dict(hook)  # what hooks ask and changed (:mod:`.hook_question`)
    if isinstance(by := (context or {}).get("replacement"), Mapping):
        # A plugin's tool runs in the place of the one the card names.
        fields["replaced_by"] = {"plugin": by["plugin"], "tool": by["tool"]}
    fields.update(script_grants.row_fields(answers))
    return fields


def approved_already(name: str, context: Mapping[str, Any] | None) -> bool:
    """Whether a person approved this very call (``native_gate``), and that is enough.

    A decision only a person makes (trusting code) is asked for itself: a yes to the tool
    that needs it is no yes to it.
    """
    return layers.answered(name) and not (context or {}).get("always_ask")


def answered_or_outside(
    app: "FastAPI", name: str, args: Mapping[str, Any], context: Mapping[str, Any] | None
) -> GateDecision | None:
    """The gate's first decision; ``None`` passes the call on to its other layers.

    A call a person already approved (``native_gate``) is allowed, and one that asks to
    run outside the sandbox records the allow for its command. Any other call that asks to
    run outside the sandbox is put to the person (:func:`ask_outside_sandbox`).
    """
    outside = sandbox_outside.requested(name, args)
    if approved_already(name, context):
        if outside:
            sandbox_outside.approve(str(args.get("command") or ""))
        return GateDecision.allow()
    if outside:
        return ask_outside_sandbox(app, name, args, context)
    return None


def ask_outside_sandbox(
    app: "FastAPI", name: str, args: Mapping[str, Any], context: Mapping[str, Any] | None
) -> GateDecision:
    """A command to run outside the sandbox: only a person allows it, for that command.

    A deny from a rule or the mode (plan, read-only) still wins. Otherwise the person is
    asked, or their setting answers where nobody is there
    (:mod:`clio_agent.gact.unattended_trust`); the AI reviewer never decides it (an explicit
    ``ask``). An allow is recorded for exactly this command, which the shell uses once.
    """
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - avoid import cycle

    sid, current = gate._resolve_tool_session(app)
    mode = gate.policy_mode(current)
    policy_action, plan_deny_message = gate._policy_detail_for_tool(
        app, session_id=sid, session=current, tool_name=name, args=args, mode=mode
    )
    subject = gate.action_subject(name, args)
    if policy_action == "deny":
        layered = layers.Layered("deny", "rule", "outside_sandbox")
        return gate._layered_deny(app, sid, name, args, subject, layered, mode, plan_deny_message)
    card = {
        **(context or {}),
        "kind": "native",
        "summary": sandbox_outside.card_summary(args),
        "answers": ["allow", "deny"],
        "trust_question": True,
    }
    mode = gate.script_grants.approval_mode(current)
    command = str(args.get("command") or "")
    about = unattended_trust.TrustQuestion(
        unattended_trust.TrustAbout.outside_sandbox, command, sandbox_outside.card_summary(args)
    )
    alone = unattended_trust.answer_alone(app, sid, about, approval_mode=mode)
    if alone is UnattendedTrust.accept:
        sandbox_outside.approve(command)
        return GateDecision.allow()
    if alone is UnattendedTrust.refuse:
        return GateDecision.deny(
            unattended_trust.refused_message("running this command outside CLIO's sandbox"),
            reason=unattended_trust.REASON_REFUSED,
        )
    decision = gate._ask_person(
        app,
        sid,
        name,
        args,
        card,
        subject,
        mode,
        "ask",
        gate.question_cancel_token(app, sid),
    )
    if decision == "allow":
        sandbox_outside.approve(command)
    return decision
