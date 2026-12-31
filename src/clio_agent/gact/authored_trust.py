"""Trust, asked about in the conversation where a plugin is first used.

A plugin that can run code runs only once the person said yes to it, and they say so on its
card (:mod:`clio_agent.gact.trust_question`), at the moment of trust and nowhere else: when CLIO
wrote it (``make_plugin``), when it is added with ``offer_plugin``, given to a child with
``spawn_agent_task``'s ``plugins``, or when one of its flows is run. Who wrote it makes no
difference to that: the person's own files, a project's and a marketplace's ask as CLIO's own
do, and a managed policy can forbid the first two (:func:`policy_refusal`).

* A plugin file (:mod:`clio_agent.plugins.personal`) is accepted, and applies where
  :class:`~clio_agent.plugins.applies_to.AppliesTo` says: what CLIO made in the conversation it
  was made in, unless the person chooses more on the card. A marketplace's is trusted, and used
  where it was asked for.
* Where nobody is there, on bypass and in a script's run, the setting of
  :mod:`clio_agent.gact.unattended_trust` answers, on the record. On bypass a yes does what the
  person's own would without choosing more. In a script's run it ends with the run.
* A plugin with only text parts needs no trust step, but a project's: its text came with the
  repository.

The files that wait and that nobody asked to use are :mod:`clio_agent.gact.plugin_questions`'.
"""

from __future__ import annotations

import asyncio
from enum import StrEnum
from pathlib import Path
from typing import Any

from clio.settings import UnattendedTrust
from clio_agent.gact import plugin_questions, unattended_trust
from clio_agent.gact.gate_decision import GateDecision
from clio_agent.gact.runtime.grants import GRANTOR_USER
from clio_agent.gact.trust_question import (
    PluginQuestion,
    TrustKind,
    chosen,
    market_question,
    placed_question,
)
from clio_agent.plugins import authored, personal_state
from clio_agent.plugins.applies_to import AppliesTo
from clio_agent.plugins.personal import PersonalPlugins, PluginFileRow
from clio_agent.plugins.personal_state import Place
from clio_agent.plugins.store import BUILTIN_MARKETPLACE, StoreError

#: Why a plugin was trusted in a conversation on bypass: nobody saw its card.
BYPASS_REASON = "authored_bypass"


class PluginState(StrEnum):
    """What has become of a plugin, as the store has it. A tool's result says it to the model."""

    #: The person accepted it. It is in effect from the next message.
    accepted = "accepted"
    #: Allowed in this conversation alone, from its next message.
    accepted_here = "accepted_here"
    #: The person said no. Nothing of this version runs.
    declined = "declined"
    #: It is saved and checked, and the person is not asked yet: CLIO still tries it.
    written = "written"
    #: Nobody has answered yet, or could. Nothing of this version runs.
    waiting = "waiting"
    #: It cannot be used: a policy forbids it, or it could not be accepted.
    refused = "refused"


def clio_session(store: Any, record: Any) -> str:
    """The conversation in which Clio wrote ``record``'s installed files, or empty."""

    if not authored.in_place(record.marketplace):
        return ""
    found = authored.authorship(store.root, _name(record), Path(record.root))
    return str(found.get("session_id") or "") if found else ""


def _name(record: Any) -> str:
    return authored.record_name(record.marketplace, record.id)


def trust_row(store: Any, record: Any) -> dict[str, Any]:
    """What a plugin is trusted as: which one, who wrote it and what changed since."""

    session = clio_session(store, record)
    by_clio = bool(session)
    market = store.marketplaces().get(record.marketplace) or {}
    trusted = (market.get("trusted_digests") or {}).get(record.id, "")
    changed = authored.changed_since(store.root, _name(record), trusted) if by_clio else None
    return {
        "plugin": record.id,
        "marketplace": record.marketplace,
        "ref": f"{record.marketplace}/{record.id}",
        "version": record.version,
        "root": record.root,
        "snapshot": str(market.get("snapshot") or ""),
        "authored_by_clio": by_clio,
        "authored_in_session": session,
        "author": "Clio" if by_clio else record.marketplace,
        # Executable files changed since the version the person trusted (None: never).
        "changed_since_trusted": changed,
    }


def needs_trust(store: Any, record: Any) -> bool:
    """Whether ``record`` is a version that runs only once the person said yes to it."""

    if record.marketplace == BUILTIN_MARKETPLACE:
        return False
    state = store.view()
    entry = state["marketplaces"].get(record.marketplace) or {}
    if entry.get("place"):
        runs = personal_state.running(state, entry, record.id)
        return runs is None or runs.root != record.root
    return record.has_executable_parts and not store.trusted(record)


def policy_refusal(place: Place, plugin: str) -> dict[str, Any] | None:
    """The typed refusal of a plugin file that the policy of this computer does not allow."""

    if not personal_state.place_allowed(place):
        whose = "My plugins is" if place is Place.personal else "The plugins of projects are"
        key = "my_plugins" if place is Place.personal else "project_plugins"
        reason, said = "plugin_place_off", f"{whose} turned off on this computer (plugins.{key})"
    elif not personal_state.plugin_allowed(plugin):
        reason = "plugin_not_allowed"
        said = f"{plugin} is not among the plugins this computer allows (plugins.allowed_files)"
    else:
        return None
    return _refused(
        reason,
        plugin,
        f"{said}. Only who manages this computer can change that.",
        PluginState.refused,
    )


def _refused(
    reason: str, plugin: str, error: str, state: PluginState, **more: Any
) -> dict[str, Any]:
    return {
        "accepted": False,
        "reason": reason,
        "state": state.value,
        "plugin": plugin,
        "error": error,
        **more,
    }


# ------------------------------------------------------------------------ asking


def _ask(
    app: Any, tool: str, question: PluginQuestion, call: dict[str, Any], *, unasked: bool
) -> GateDecision:
    """Put the question to the conversation's permission gate, and wait for the person.

    ``unasked``: nobody is there and the run accepts. The gate's rules still judge the call."""

    gate = app.state.make_permission_gate()
    return gate(
        tool,
        {**question.encode(), **call},
        {
            **plugin_questions.gate_card(question),
            "always_ask": not unasked,
            "trust_question": True,
            "trust_accepted": unasked,
        },
        changeable=False,  # the answer is about this plugin, whatever a hook would make of it
    )


def trust_plugin(store: Any, row: dict[str, Any], *, reason: str, run: str = "") -> None:
    """Trust the plugin of a :func:`trust_row`, until ``run`` ends when one is named."""

    store.trust(
        row["marketplace"],
        reason=reason,
        snapshot=row["snapshot"],
        plugins=frozenset({row["plugin"]}),
        run=run,
    )


def _question(
    files: PersonalPlugins, record: Any, row: PluginFileRow | None, where: str, more: dict[str, Any]
) -> PluginQuestion:
    if row is None:
        return market_question(files.store, record, where=where, **more)
    assert row.waiting is not None
    return placed_question(files, row.waiting, record, where=where, **more)


async def permit_plugin(
    app: Any,
    session_id: str,
    record: Any,
    *,
    tool: str,
    call: dict[str, Any],
    where: str,
    flow: dict[str, str] | None = None,
    propose: AppliesTo | None = None,
) -> dict[str, Any]:
    """Ask once to use ``record`` before it reaches ``where`` (this conversation, a child).

    Args:
        app: The app.
        session_id: The conversation the question is put to.
        record: The version to use: the one that waits, when one does.
        tool: The tool that needs it.
        call: What else of its call the question shows.
        where: What it is wanted for, in the question's words.
        flow: The flow that is to run, as ``{"flow": id, "file": path}``.
        propose: Where the card proposes a plugin file is used; the person chooses.

    Returns:
        ``{"trusted": True, "asked": ..., "state": ...}`` when it may be used, or a typed
        refusal with its ``state``: ``plugin_not_trusted`` (the person said no, now or
        before, or nobody could be asked), ``plugin_place_off`` and ``plugin_not_allowed``
        (the policy of this computer), ``plugin_id_taken`` and the like (the file cannot be
        used as it is), or ``plugin_trust_failed`` (the store refused, such as content that
        changed while asked).
    """

    from clio_agent.gact.project_plugins import session_plugins  # noqa: PLC0415
    from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415

    files = session_plugins(app, session_id)
    store = files.store
    if not await asyncio.to_thread(needs_trust, store, record):
        return {"trusted": True, "plugin": record.id, "asked": False}

    def prepared() -> tuple[PluginFileRow | None, dict[str, Any] | None]:
        entry = store.marketplaces().get(record.marketplace) or {}
        if not entry.get("place"):
            return None, None
        if refusal := policy_refusal(Place(entry["place"]), record.id):
            return None, refusal
        ref = f"{record.marketplace}/{record.id}"
        row = next((row for row in files.listed() if row.ref == ref), None)
        return row, _cannot_ask(record.id, row)

    row, refusal = await asyncio.to_thread(prepared)
    if refusal is not None:
        return refusal
    more: dict[str, Any] = {}
    if flow is not None:
        more = {"trust_kind": TrustKind.run_flow, **flow}
    if row is not None:
        session = app.state.sessions.get(session_id)
        more["workspace_id"] = str(getattr(session, "workspace_id", "") or "")
        more["propose"] = propose
    question = await asyncio.to_thread(_question, files, record, row, where, more)
    alone = await asyncio.to_thread(unattended_trust.what_now, app, session_id)
    about = _about(question, record)
    if alone is UnattendedTrust.refuse:
        await asyncio.to_thread(unattended_trust.record, app, session_id, about, alone)
        return _refused(
            unattended_trust.REASON_REFUSED,
            record.id,
            unattended_trust.refused_message(f"using {record.id!r}"),
            PluginState.waiting,
        )
    if row is not None and alone is UnattendedTrust.ask:
        await asyncio.to_thread(plugin_questions.settle, app)
        there = plugin_questions.open_question(app, row.ref, session_id)
        if there is not None:
            return await _joined(app, files, record.id, there)
    unasked = alone is UnattendedTrust.accept
    decision = await asyncio.to_thread(_ask, app, tool, question, call, unasked=unasked)
    answered = plugin_questions.answered_row(app, question.question_id) or {}
    asked = plugin_questions.asked_now(app, question)
    comment = str(answered.get("comment") or "")
    said = {"comment": comment} if comment else {}
    try:
        if unasked and decision == "allow":
            accepted, state = await asyncio.to_thread(
                _trust_alone, app, session_id, files, question, record, row
            )
            if not await asyncio.to_thread(is_unattended, app, session_id):  # recorded there
                await asyncio.to_thread(unattended_trust.record, app, session_id, about, alone)
            if isinstance(accepted, dict):  # until a script's run ends
                return accepted
        elif row is not None:
            accepted = await asyncio.to_thread(
                plugin_questions.decided, app, session_id, files, question, decision
            )
        else:
            accepted = await asyncio.to_thread(_trust_market, app, store, record, decision)
    except StoreError as exc:
        return _refused("plugin_trust_failed", record.id, str(exc), PluginState.waiting, **said)
    if accepted is None:
        by_person = answered.get("grantor") == GRANTOR_USER
        return _refused(
            "plugin_not_trusted",
            record.id,
            f"using {record.id!r} was not allowed: {decision.message or decision}",
            PluginState.declined if by_person else PluginState.waiting,
            **said,
        )
    state = state if unasked else PluginState.accepted
    said_yes = "accepted" if row is not None else "allowed_to_use"
    return {
        "trusted": True,
        "plugin": record.id,
        "asked": True,
        "state": state.value,
        "ref": f"{accepted.marketplace}/{accepted.id}",
        "applies_to": (chosen(asked, answered) or asked.applies_to).value,
        "proposal_shown": asked.proposed is not None,
        "trust_reason": BYPASS_REASON if unasked else said_yes,
        **said,
    }


async def _joined(
    app: Any, files: PersonalPlugins, plugin: str, row: dict[str, Any]
) -> dict[str, Any]:
    """The answer to the card about ``plugin`` that is open here already: there is never a second."""

    if row["tool_call"]["tool_name"] != plugin_questions.TOOL:
        return _refused(
            "plugin_question_open",
            plugin,
            f"another call of this turn is asking about {plugin!r}, and its card shows this version",
            PluginState.waiting,
        )
    accepted = await asyncio.to_thread(plugin_questions.await_answer, app, files, row)
    comment = str(row.get("comment") or "")
    said = {"comment": comment} if comment else {}
    if accepted is None:
        by_person = row.get("grantor") == GRANTOR_USER and row.get("action") == "deny"
        return _refused(
            "plugin_not_trusted",
            plugin,
            f"using {plugin!r} was not allowed",
            PluginState.declined if by_person else PluginState.waiting,
            **said,
        )
    ref = f"{accepted.marketplace}/{accepted.id}"
    now = await asyncio.to_thread(
        lambda: next(found for found in files.listed() if found.ref == ref)
    )
    return {
        "trusted": True,
        "plugin": plugin,
        "asked": True,
        "state": PluginState.accepted.value,
        "ref": ref,
        "applies_to": now.applies_to.value,
        "trust_reason": "accepted",
        **said,
    }


def _cannot_ask(plugin: str, row: PluginFileRow | None) -> dict[str, Any] | None:
    """Why a plugin file that does not run cannot be asked about, as a refusal."""

    if row is not None and row.waiting is not None:
        if not row.waiting.set_aside:
            return None
        return _refused(
            "plugin_not_trusted",
            plugin,
            f"the person said no to exactly this version of {plugin!r} before. They can accept "
            "it in My plugins; a changed version is asked about again.",
            PluginState.declined,
        )
    problems = [problem.to_dict() for problem in row.diagnostics] if row is not None else []
    first = problems[0] if problems else {}
    return _refused(
        str(first.get("code") or "plugin_not_installed"),
        plugin,
        str(first.get("message") or f"{plugin} is no plugin file here"),
        PluginState.refused,
        diagnostics=problems,
    )


def _about(question: PluginQuestion, record: Any) -> unattended_trust.TrustQuestion:
    return unattended_trust.TrustQuestion(
        unattended_trust.TrustAbout.plugin,
        subject=f"{record.marketplace}/{record.id}",
        question=str(plugin_questions.gate_card(question)["summary"]),
        plugin=record.id,
    )


def _trust_alone(
    app: Any,
    session_id: str,
    files: PersonalPlugins,
    question: PluginQuestion,
    record: Any,
    row: PluginFileRow | None,
) -> tuple[Any, PluginState]:
    """Trust a plugin nobody was asked about: until a script's run ends, or as the person's own
    yes in a conversation on bypass would, which for what CLIO made is for that conversation."""

    from clio_agent.gact.plugin_authoring import installed_changed  # noqa: PLC0415
    from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415

    store = files.store
    if is_unattended(app, session_id):
        return _trust_for_run(app, session_id, store, record), PluginState.accepted_here
    if row is not None:
        accepted = plugin_questions.accept_alone(app, session_id, files, question)
    else:
        trust_plugin(store, trust_row(store, record), reason=BYPASS_REASON)
        installed_changed(app)
        accepted = record
    here = row is not None and question.applies_to is AppliesTo.here
    return accepted, PluginState.accepted_here if here else PluginState.accepted


def _trust_market(app: Any, store: Any, record: Any, decision: GateDecision) -> Any:
    from clio_agent.gact.plugin_authoring import installed_changed  # noqa: PLC0415

    if decision != "allow":
        return None
    trust_plugin(store, trust_row(store, record), reason="allowed_to_use")
    installed_changed(app)
    return record


def _trust_for_run(app: Any, session_id: str, store: Any, record: Any) -> dict[str, Any]:
    """Trust a plugin in a script's run, until the run ends."""

    from clio_agent.gact import run_trust, unattended  # noqa: PLC0415
    from clio_agent.gact.plugin_authoring import installed_changed  # noqa: PLC0415

    run = unattended.run_root(app, session_id).id
    trust_plugin(store, trust_row(store, record), reason=run_trust.REASON, run=run)
    installed_changed(app)
    unattended.record_trusted(app, session_id, record.id, marketplace=record.marketplace)
    run_trust.end_with_turn(app, run)
    return {
        "trusted": True,
        "plugin": record.id,
        "asked": True,
        "state": PluginState.accepted_here.value,
        "ref": f"{record.marketplace}/{record.id}",
        "applies_to": AppliesTo.here.value,
        "trust_reason": run_trust.REASON,
    }


# ----------------------------------------------------------------------- finding


def find_record(app: Any, ref: str, session_id: str = "") -> Any | None:
    """The installed record ``ref`` (``market/id`` or a bare id) names, newest first.

    The version that waits for the person comes before the one that runs. A bare id also names
    a plugin of the project ``session_id`` works in; a project's marketplace names its own.
    """

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_project  # noqa: PLC0415

    store = plugin_service(app).store
    market, _, plugin = ref.rpartition("/")
    plugin = (plugin or ref).split("@", 1)[0]
    project = store.project_of(market) or session_project(app, session_id)
    pending = {(r.marketplace, r.id): r for r in store.pending(project)}
    rows = [pending.pop((r.marketplace, r.id), r) for r in store.records(project)]
    rows = [
        r
        for r in (*rows, *pending.values())
        if r.id == plugin and (not market or r.marketplace == market)
    ]
    return rows[-1] if rows else None


async def permit_child_plugins(
    app: Any, session_id: str, change: dict[str, list[str]]
) -> dict[str, Any] | None:
    """Before a child starts with ``change["add"]``: every added plugin installed and
    trusted, one that is not asked about once. ``None`` when the child may start,
    else the typed refusal the spawn returns (nothing is started)."""

    for ref in change.get("add") or []:
        record = await asyncio.to_thread(find_record, app, ref, session_id)
        if record is None:
            return {
                "accepted": False,
                "reason": "plugin_not_installed",
                "plugin": ref,
                "error": f"no installed plugin is {ref!r}",
            }
        permit = await permit_plugin(
            app,
            session_id,
            record,
            tool="spawn_agent_task",
            call={"plugins": change},
            where="a child",
        )
        if not permit.get("trusted"):
            return permit
    return None


__all__ = [
    "PluginState",
    "clio_session",
    "find_record",
    "needs_trust",
    "permit_child_plugins",
    "permit_plugin",
    "policy_refusal",
    "trust_plugin",
    "trust_row",
]
