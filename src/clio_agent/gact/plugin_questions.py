"""Plugin files that wait for the person, noticed and asked about in a conversation.

A person saves a plugin file, or a ``git pull`` brings one: nobody called a tool, and it waits
to be accepted. :func:`notice` finds it, before each message and while a conversation is open,
and :func:`ask_waiting` puts its question (:mod:`clio_agent.gact.trust_question`) to the
conversation the person is in. The conversation goes on meanwhile: the version accepted before
keeps running, and nothing of a new one does.

* A version is asked about in one conversation at a time. When the person writes in another
  while nobody watches the first, the question moves to them.
* Nobody is asked in a script's run, in a subagent's session or in a page's, and not about a
  plugin that applies only in other conversations. A plugin CLIO just made is asked about only
  in the conversation it was made in.
* What CLIO wrote is asked about by the tool that wrote it (:mod:`.authored_trust`). Only when
  that turn ended without an answer is it asked about here.
* One question is about one plugin, not about one version: while it is open and the file changes,
  the question is brought to the version that waits now (:func:`settle`, ``permission.updated``).
  An answer names the version the person saw (``version_id`` of its ``input``), and one about a
  version that is not there any more is refused (:func:`check_seen`).
* An answer given elsewhere (My plugins, a file that is gone) settles the question.

In a conversation on bypass nobody is asked: its setting answers
(:mod:`clio_agent.gact.unattended_trust`).

A yes accepts exactly the version shown. When that fails, such as a package that cannot be had,
the question is asked again with what went wrong.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from clio.settings import UnattendedTrust
from clio_agent.gact import plugin_scope, unattended_trust
from clio_agent.gact.gate_decision import GateDecision
from clio_agent.gact.permission_delivery import publish_permission_event
from clio_agent.gact.runtime.app_state import per_app_dict
from clio_agent.gact.runtime.grants import GRANTOR_USER
from clio_agent.gact.trust_question import (
    PluginQuestion,
    Problem,
    chosen,
    content_of,
    placed_question,
    wants_keeping,
)
from clio_agent.gact.views import made_viewers
from clio_agent.plugins import authored, personal_state
from clio_agent.plugins.applies_to import AppliesTo
from clio_agent.plugins.personal import PersonalPlugins, Waiting
from clio_agent.plugins.personal_state import Place
from clio_agent.plugins.records import PluginRecord
from clio_agent.plugins.store import StoreError

logger = logging.getLogger(__name__)

#: The permission row's tool name of a question no tool call asks.
TOOL = "plugin_file"
#: The questions open at once in a conversation; the next follows an answer.
MAX_OPEN = 3
#: Why a question closed without the person's answer to it.
SETTLED_ELSEWHERE = "plugin_settled_elsewhere"
#: Why a file waits with no question: asking about it failed.
QUESTION_FAILED = "plugin_question_failed"
#: How often asking about one version is tried. My plugins has it all the same.
MAX_TRIES = 3

_LOCK = threading.Lock()


def notice(app: Any, project: str | None) -> bool:
    """Look at the plugin files of the person and of ``project``; whether anything changed."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.plugin_authoring import installed_changed  # noqa: PLC0415

    files = PersonalPlugins(plugin_service(app).store, project)
    try:
        changed = bool(files.refresh())
    except (StoreError, OSError) as exc:
        # What was accepted goes on; the next look tries again.
        logger.error("plugin files not read reason=plugin_files_unreadable: %r", exc)
        return False
    if changed:
        installed_changed(app)
    return changed


# ------------------------------------------------------------------------ asking


def ask_waiting(app: Any, session_id: str) -> None:
    """Ask in a conversation about the plugin files that wait and apply to it.

    It returns at once. Each question waits as long as the person does, on a thread of its own.
    """

    from clio_agent.gact.connector_follow import open_session_ids  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_plugins  # noqa: PLC0415

    if not asks_in(app, session_id):
        return
    settle(app)  # an open question is about what waits now, before another is asked
    files = session_plugins(app, session_id)
    waiting = [row for row in files.waiting() if _applies(app, session_id, files, row)]
    if not waiting:
        return
    watched = set(open_session_ids(app)) - {session_id}
    asked = _open(app)
    for row in waiting:
        if _failures(app).get(f"{row.ref} {row.version}", 0) >= MAX_TRIES:
            continue  # each failure was logged
        with _LOCK:
            now = asked.get(row.ref)
            if now is not None and now.version == row.version:
                if now.session_id in {session_id, *watched}:
                    continue
            elif now is None and _asked_by_a_tool(app, row):
                continue
            if sum(it.session_id == session_id for it in asked.values()) >= MAX_OPEN:
                return
            mine = asked[row.ref] = _Asked(session_id, row.version)
        if now is not None:
            now.withdrawn.set()
        threading.Thread(
            target=_ask,
            args=(app, files, row, mine),
            name=f"clio-plugin-question-{row.ref}",
            daemon=True,
        ).start()


class _Asked:
    """One open question of this module."""

    def __init__(self, session_id: str, version: str) -> None:
        self.session_id = session_id
        self.version = version
        #: Ends its wait without an answer.
        self.withdrawn = threading.Event()


def _open(app: Any) -> dict[str, _Asked]:
    """The open questions, by plugin."""

    return per_app_dict("plugin_file_questions", app=app)


def _failures(app: Any) -> dict[str, int]:
    """How often asking about a version of a plugin file failed, by ``ref version``."""

    return per_app_dict("plugin_file_question_failures", app=app)


def failed_so_far(app: Any) -> int:
    """How many questions failed: when it grows, a file waits that nobody was asked about."""

    return sum(list(_failures(app).values()))


def asks_in(app: Any, session_id: str) -> bool:
    """Whether the person is told and asked about plugin files in this session."""

    from clio_agent.gact.agents.resolution import takes_plugin_files  # noqa: PLC0415
    from clio_agent.gact.session_kind import session_kind  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    return (
        session is not None
        and session_kind(session) in ("conversation", "branch")
        and takes_plugin_files(app, session_id)
    )


def _applies(app: Any, session_id: str, files: PersonalPlugins, row: Waiting) -> bool:
    """Whether the version would be used here, and nobody is about to be asked by CLIO."""

    if _being_written(app, files, row):
        return False
    if row.choices:  # what CLIO made for one conversation is no matter of another
        made = plugin_scope.conversation_of(app, plugin_scope.made_in(files, row.ref))
        return made == session_id
    return row.applies_to is not AppliesTo.here or held_in(app, session_id, row.ref)


def held_in(app: Any, session_id: str, ref: str) -> bool:
    """Whether the session has the plugin ``ref`` among those it runs with."""

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        session_resolution,
    )

    try:
        held = session_resolution(app, session_id).plugins
    except SessionAgentUnavailable:
        return False
    market, _, plugin = ref.partition("/")
    return any((it["marketplace"], it["id"]) == (market, plugin) for it in held)


def _being_written(app: Any, files: PersonalPlugins, row: Waiting) -> bool:
    """Whether CLIO wrote this version in a turn that still runs, which asks itself."""

    from clio_agent.gact.session_settings_change import turn_running  # noqa: PLC0415

    record = candidate(files, row.ref)
    if record is None:
        return False
    name = authored.record_name(record.marketplace, record.id)
    found = authored.authorship(files.store.root, name, Path(record.root))
    return found is not None and turn_running(app, str(found.get("session_id") or ""))


def _asked_by_a_tool(app: Any, row: Waiting) -> bool:
    return any(
        held.get("ref") == row.ref and held.get("version_id") == row.version
        for held in _payloads(app)
    )


def _ask(app: Any, files: PersonalPlugins, row: Waiting, mine: _Asked) -> None:
    """Ask until the person decides, or the question goes away."""

    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - import cycle

    session_id, problem = mine.session_id, None
    wanted: AppliesTo | None = None
    try:
        while (record := candidate(files, row.ref)) is not None:
            session = app.state.sessions.get(session_id)
            question = placed_question(
                files,
                row,
                record,
                workspace_id=str(getattr(session, "workspace_id", "") or ""),
                problem=problem,
            )
            if wanted in question.applies_to_choices:  # what they chose before it failed
                question = question.model_copy(update={"applies_to": wanted})
            alone = unattended_trust.what_now(app, session_id)
            if alone is not UnattendedTrust.ask:
                _answer_alone(app, session_id, files, question, alone)
                return
            answer = gate._ask_person(  # noqa: SLF001 - CLIO's one way to ask a person
                app,
                session_id,
                TOOL,
                question.encode(),
                gate_card(question),
                question.plugin,
                gate.script_grants.approval_mode(session),
                "ask",
                mine.withdrawn,
            )
            try:
                decided(app, session_id, files, question, answer)
            except StoreError as exc:
                problem = Problem(code=exc.code, message=str(exc))
                said = answered_row(app, question.question_id) or {}
                wanted = (said.get("resolution_input") or {}).get("applies_to")
                logger.warning("plugin not accepted reason=%s ref=%s", exc.code, row.ref)
                again = next((it for it in files.waiting() if it.ref == row.ref), None)
                if again is None:
                    return
                row = again
                mine.version = again.version
                continue
            return
    except Exception:
        tried = _failures(app).get(f"{row.ref} {row.version}", 0) + 1
        logger.exception(
            "plugin question failed reason=%s ref=%s version=%s session=%s try=%s of %s",
            *(QUESTION_FAILED, row.ref, row.version, session_id, tried, MAX_TRIES),
        )
        _failures(app)[f"{row.ref} {row.version}"] = tried
    finally:
        with _LOCK:
            asked = _open(app)
            if asked.get(row.ref) is mine:
                del asked[row.ref]


def _answer_alone(
    app: Any,
    session_id: str,
    files: PersonalPlugins,
    question: PluginQuestion,
    answer: UnattendedTrust,
) -> None:
    """What the conversation's setting does with a file that waits; a refused one goes on
    waiting for the person."""

    if answer is UnattendedTrust.accept:
        accept_alone(app, session_id, files, question)
    about = unattended_trust.TrustQuestion(
        unattended_trust.TrustAbout.plugin,
        subject=question.ref,
        question=str(gate_card(question)["summary"]),
        plugin=question.plugin,
    )
    unattended_trust.record(app, session_id, about, answer)


def gate_card(question: PluginQuestion) -> dict[str, Any]:
    """How the permission request of a question reads where its card is not drawn."""

    name = (question.card.title if question.card else "") or question.plugin
    if question.difference is not None:
        title = f"Accept the change to {name}"
    else:
        title = f"Use {name}"
    whose = "written by Clio" if question.authored_by_clio else ""
    if question.place is Place.project:
        whose = "from this project's files"
    summary = " ".join(filter(None, (title, whose and f"({whose})"))) + "?"
    return {
        "kind": "native",
        "permission_title": title,
        "summary": summary,
        "answers": ["allow", "deny"],
        "always_ask": True,
    }


# ---------------------------------------------------------------------- deciding


def decided(
    app: Any,
    session_id: str,
    files: PersonalPlugins,
    question: PluginQuestion,
    answer: GateDecision,
) -> PluginRecord | None:
    """Do what the person answered about a plugin file: accept it where they chose, or not ask
    again. One that applies only where it is added is added to the conversation they answered in.

    Returns:
        The version that runs from the next message, in the place it is in now; ``None`` after a no, or when nobody
        answered.

    Raises:
        StoreError: The version cannot be accepted, as
            :meth:`~clio_agent.plugins.personal.PersonalPlugins.accept` says.

    The question is taken as it was when they answered: it may have been brought to a newer version
    since it was asked.
    """

    row = answered_row(app, question.question_id) or {}
    question = asked_now(app, question)
    by_person = row.get("grantor") == GRANTOR_USER
    if answer != "allow":
        if by_person:
            from clio_agent.gact.plugin_authoring import installed_changed  # noqa: PLC0415

            with contextlib.suppress(StoreError):  # it changed again: that is asked about
                files.decline(question.ref, question.version_id)
                installed_changed(app)
        return None
    there = accepted_already(files, question)
    if not by_person:
        return there
    if there is not None:  # accepted elsewhere first, and maybe moved: this yes counts as well
        question = question.model_copy(update={"ref": f"{there.marketplace}/{there.id}"})
    return _accept(
        app,
        session_id,
        files,
        question,
        chosen(question, row),
        keep=wants_keeping(row),
        answer=row.get("resolution_input"),
    )


def accept_alone(
    app: Any, session_id: str, files: PersonalPlugins, question: PluginQuestion
) -> PluginRecord:
    """Accept the version of a question nobody was asked, in a conversation that accepts what
    it would ask (:mod:`clio_agent.gact.unattended_trust`).

    Raises:
        StoreError: As :func:`decided`.
    """

    return accepted_already(files, question) or _accept(
        app, session_id, files, question, None, keep=False, seen=False
    )


def _accept(
    app: Any,
    session_id: str,
    files: PersonalPlugins,
    question: PluginQuestion,
    applies_to: AppliesTo | None,
    *,
    keep: bool,
    seen: bool = True,
    answer: Mapping[str, Any] | None = None,
) -> PluginRecord:
    from clio_agent.gact.plugin_authoring import installed_changed  # noqa: PLC0415

    record = files.accept(
        question.ref, question.version_id, keep_applying=keep, seen=seen, applies_to=applies_to
    )
    ref = f"{record.marketplace}/{record.id}"
    made_viewers.keep(files.store, ref, made_viewers.agreed(question.opens, answer))
    if (applies_to or question.applies_to) is AppliesTo.here:
        if why := plugin_scope.use_in(app, session_id, ref):
            logger.warning(
                "plugin not added reason=plugin_does_not_fit ref=%s session=%s: %s",
                *(ref, session_id, why),
            )
    installed_changed(app)
    return record


def accepted_already(files: PersonalPlugins, question: PluginQuestion) -> PluginRecord | None:
    """The version of a question when it runs by now: it was accepted in My plugins."""

    return _running(files.store.view(), question.ref, question.content)


def _running(state: Mapping[str, Any], ref: str, content: str) -> PluginRecord | None:
    """The running version of a plugin file whose files are ``content``, in its place or, once
    it was moved there, in another."""

    market, _, plugin = ref.partition("/")
    markets = state["marketplaces"]
    moved = [name for name, entry in markets.items() if entry.get("place") and name != market]
    for name in (market, *moved):
        entry = markets.get(name)
        runs = personal_state.running(state, entry, plugin) if entry else None
        if runs is not None and content_of(runs) == content:
            return runs
    return None


def candidate(files: PersonalPlugins, ref: str) -> PluginRecord | None:
    """The version of a plugin file that waits, whether or not the person said no to it."""

    market, _, plugin = ref.partition("/")
    state = files.store.view()
    entry = state["marketplaces"].get(market)
    return personal_state.candidate(state, entry, plugin) if entry else None


# ------------------------------------------------------------- the open requests


def answered_row(app: Any, question_id: str) -> dict[str, Any] | None:
    """The permission request of a question, by the question's id; ``None``: there is none."""

    for row in list(app.state.permissions.values()):
        if _payload(row).get("question_id") == question_id:
            return row
    return None


def _payload(row: Mapping[str, Any]) -> dict[str, Any]:
    call = row.get("tool_call")
    held = call.get("input") if isinstance(call, Mapping) else None
    return held if isinstance(held, dict) else {}


def _payloads(app: Any) -> Iterator[dict[str, Any]]:
    for row in list(app.state.permissions.values()):
        if row.get("status") == "pending" and (held := _payload(row)).get("question_id"):
            yield held


def asked_now(app: Any, question: PluginQuestion) -> PluginQuestion:
    """A question as it stands on its card: with the version it was last brought to."""

    row = answered_row(app, question.question_id)
    return question if row is None else _question_of(row)


def _question_of(row: Mapping[str, Any]) -> PluginQuestion:
    held = _payload(row)
    return PluginQuestion.model_validate(
        {key: held[key] for key in PluginQuestion.model_fields if key in held}
    )


class QuestionMoved(ValueError):
    """The answer is about a version of a plugin that the card does not show any more."""


def check_seen(row: Mapping[str, Any], answer: Mapping[str, Any] | None) -> None:
    """Refuse an answer about a version of a plugin that is not the one on the card now.

    Raises:
        QuestionMoved: With what the person reads on the card.
    """

    seen = str((answer or {}).get("version_id") or "")
    held = _payload(row)
    if seen and held.get("question_id") and seen != held.get("version_id"):
        raise QuestionMoved(
            "The plugin changed while you were looking at it. The card shows the new version now: "
            "look at it, and answer again."
        )


def open_question(app: Any, ref: str, session_id: str) -> dict[str, Any] | None:
    """The open permission request about a plugin file in a conversation, if there is one."""

    return next(
        (
            row
            for row in list(app.state.permissions.values())
            if row.get("status") == "pending"
            and row.get("session_id") == session_id
            and _payload(row).get("place")
            and _payload(row).get("ref") == ref
        ),
        None,
    )


def await_answer(app: Any, files: PersonalPlugins, row: dict[str, Any]) -> PluginRecord | None:
    """Wait for the answer to a question that was open already, and is not this call's own.

    What asked it (:func:`ask_waiting`) does what the person answers; this waits until that is done.
    A turn that is stopped stops waiting, and leaves the question open.

    Returns:
        The version that runs, as :func:`decided`.
    """

    from clio_agent.gact.approval_wait_timing import track_approval_wait  # noqa: PLC0415
    from clio_agent.runtime.cancellation import cancellation_requested  # noqa: PLC0415
    from clio_agent.runtime.commitment_activity import track  # noqa: PLC0415

    ref = str(_payload(row)["ref"])
    with track(True, session_id=str(row["session_id"])), track_approval_wait(row):
        # Its thread ends once the answer was carried out, and asks again when it could not be.
        while row.get("status") == "pending" or ref in _open(app):
            if cancellation_requested():
                return None
            time.sleep(0.1)
    return accepted_already(files, _question_of(row))


def settle(app: Any) -> None:
    """Bring the open questions about plugin files up to date: one whose file changed is about the
    version that waits now, and one that was answered elsewhere (accepted or declined in My plugins,
    or the file is gone) is closed."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.permission_gate import resolve_permission  # noqa: PLC0415
    from clio_agent.plugins.personal_versions import version_id  # noqa: PLC0415

    store = plugin_service(app).store
    # The questions first: read after them, the store has every version they are about. The other
    # way round, one asked in between would be closed as if its file were gone.
    rows = list(app.state.permissions.items())
    state = store.view()
    for pid, row in rows:
        held = _payload(row)
        # A question about a host has a place too: where the host is.
        about_file = held.get("question_id") and held.get("place")
        if row.get("status") != "pending" or not about_file:
            continue
        market, _, plugin = str(held.get("ref") or "").partition("/")
        entry = state["marketplaces"].get(market)
        waits = personal_state.candidate(state, entry, plugin) if entry else None
        if entry and waits is not None and not personal_state.is_aside(entry, plugin, waits.root):
            if version_id(waits.root) == held["version_id"] or _bring(app, row):
                continue
        accepted = _running(state, f"{market}/{plugin}", str(held.get("content"))) is not None
        row["reason"] = row["settled_by"] = SETTLED_ELSEWHERE
        logger.info(
            "plugin question closed reason=%s ref=%s version=%s session=%s accepted=%s",
            *(SETTLED_ELSEWHERE, held.get("ref"), held["version_id"], row.get("session_id")),
            accepted,
        )
        resolve_permission(app, pid, "allow" if accepted else "deny", grantor="system")


def _bring(app: Any, row: dict[str, Any]) -> bool:
    """Have an open question be about the version that waits now; whether one does."""

    from clio_agent.gact.folder_access import FOLDER_RESOLUTION_LOCK  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_plugins  # noqa: PLC0415

    session_id, before = str(row["session_id"]), _question_of(row)
    files = session_plugins(app, session_id)
    waiting = next((it for it in files.waiting() if it.ref == before.ref), None)
    record = candidate(files, before.ref)
    if waiting is None or record is None:
        return False
    session = app.state.sessions.get(session_id)
    question = placed_question(
        files,
        waiting,
        record,
        workspace_id=str(getattr(session, "workspace_id", "") or ""),
        where=before.where,
        propose=before.proposed,
        question_id=before.question_id,
        trust_kind=before.trust_kind,
        flow=before.flow,
        file=before.file,
    )
    shown = gate_card(question)
    with FOLDER_RESOLUTION_LOCK:  # an answer is about the version before, or about this one
        if row.get("status") != "pending":
            return True
        call = {k: v for k, v in _payload(row).items() if k not in PluginQuestion.model_fields}
        row["tool_call"]["input"] = {**question.encode(), **call}
        row["summary"], row["title"] = shown["summary"], shown["permission_title"]
    with _LOCK:
        if (mine := _open(app).get(before.ref)) is not None:
            mine.version = question.version_id
    logger.info(
        "plugin question brought to another version ref=%s from=%s to=%s",
        *(before.ref, before.version_id, question.version_id),
    )
    publish_permission_event(
        app,
        "permission.updated",
        owner_session_id=session_id,
        payload={
            "permission_id": row["id"],
            "question_id": question.question_id,
            "session_id": session_id,
            "version_id": question.version_id,
        },
    )
    return True


__all__ = [
    "MAX_OPEN",
    "SETTLED_ELSEWHERE",
    "TOOL",
    "QuestionMoved",
    "accept_alone",
    "accepted_already",
    "answered_row",
    "ask_waiting",
    "asked_now",
    "await_answer",
    "candidate",
    "check_seen",
    "decided",
    "gate_card",
    "notice",
    "open_question",
    "settle",
]
