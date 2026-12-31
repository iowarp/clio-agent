"""Nobody is there: what now? The one answer for every question of trust in a plugin.

A question of trust is one a person answers about a plugin: whether it may be used, what its
behaviors ask, a host, a method, a sign-in or a capability of a page its card does not have, and its process where
nothing can confine it. In a script's run it is also whether the agent may read a path a read
rule asks about, such as CLIO's own files.

Nobody is there to answer in a script's run (:mod:`clio_agent.gact.unattended`), and in a
conversation whose approval mode accepts everything (``bypass``). Then one setting decides for
all of them, :data:`TRUST_KEY`, a :class:`~clio.settings.UnattendedTrust`:

* ``accept``, the default: it goes on, and the yes is recorded on the run.
* ``refuse``: it does not, with the reason :data:`REASON_REFUSED`, also recorded.
* ``ask``: the question waits for a person, as when one is there.

It is a setting of the conversation (:mod:`clio_agent.gact.session_settings`), a setting of the
server, and a managed policy can lock it. Every place that would ask calls :func:`answer_alone`
first (or :func:`what_now`, and :func:`record` once it is done) and has no rule of its own.

What an automatic yes gives lasts as long as the person meant it to. ``bypass`` is the
person's own standing yes, so a plugin or a host is kept as if they had pressed Allow. What a
script's run was given ends with the run.

On bypass a person may well be at the screen. A behavior that was installed to ask says so
(``hook.ask(always=True)``) and asks there. What a behavior says of its own question makes the
answer stricter, never looser (:func:`_stricter`).

Not covered: the stored sign-ins and CLIO's own server, which stay closed whatever the setting
says; a rule that denies; what needs a value only a person has; and what is no trust in a plugin:
leaving the sandbox, writing outside the workspace, the network rules and spending on another
account (``docs/PERMISSIONS.md`` says what each does with nobody there). What an agent was started with by name is its script's to say: the person's plugin
files do not join a script's agent, whatever this setting is.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from clio.hooks.words import Unattended
from clio.settings import UnattendedTrust
from clio_agent import conf
from clio_agent.gact.unattended import ANSWERS_KEY, REASON_NO_PERSON, is_unattended, run_root

logger = logging.getLogger(__name__)

#: The setting, of a conversation and of the server.
TRUST_KEY = "trust.unattended"
TRUST_ENV = "CLIO_TRUST_UNATTENDED"
#: Why nobody was asked in a conversation whose approval mode accepts everything.
REASON_BYPASS = "approval_mode_bypass"
#: The typed reason of what the setting refused.
REASON_REFUSED = "unattended_trust_refused"
#: The semantic event of an answer nobody gave.
EVENT_TYPE = "trust.answered_unattended"

_BYPASS = "bypass"
_LOCK = threading.Lock()


class TrustAbout(StrEnum):
    """What a question of trust is about."""

    #: A question a behavior or another part of a plugin asks.
    hook = "hook"
    #: A plugin nobody has accepted yet.
    plugin = "plugin"
    #: A plugin's process where nothing on this computer can confine it.
    own_access = "own_access"
    #: A host a plugin did not declare.
    host = "host"
    #: A request that is no ``GET`` or ``HEAD`` from code that says it only reads.
    method = "method"
    #: A sign-in at an endpoint the person did not connect.
    sign_in = "sign_in"
    #: What a page wants that its plugin does not list, such as the microphone.
    capability = "capability"
    #: A path a read rule asks about, CLIO's own files included, in a script's run.
    file = "file"


@dataclass(frozen=True)
class TrustQuestion:
    """One question of trust.

    Attributes:
        about: What kind it is.
        subject: What exactly is trusted: a host, a path, a command, a plugin's name.
        question: What the person would read.
        plugin: The plugin that asks or is asked about.
        hook: The behavior that asks.
        always: The behavior wants its question asked wherever a person can be reached.
        unattended: What the behavior wants where nobody can be.
    """

    about: TrustAbout
    subject: str
    question: str = ""
    plugin: str = ""
    hook: str = ""
    always: bool = False
    unattended: Unattended | None = None


def check_setting(value: Any, _unattended: bool = False) -> str:
    """A value of :data:`TRUST_KEY`.

    Raises:
        ValueError: It is none of :class:`~clio.settings.UnattendedTrust`.
    """

    try:
        return UnattendedTrust(str(value).strip().lower()).value
    except ValueError:
        raise ValueError(f"takes {', '.join(UnattendedTrust)}, not {value!r}") from None


def server_setting() -> UnattendedTrust:
    """The server's own value. A workspace's file cannot set it."""

    given: str = conf.resolve(
        "trust.unattended", env="CLIO_TRUST_UNATTENDED", default="accept", user_only=True
    )
    return UnattendedTrust(check_setting(given))


def setting_of(app: Any, session_id: str) -> UnattendedTrust:
    """The value that holds in a conversation."""

    from clio_agent.gact.session_settings import session_value  # noqa: PLC0415

    own = session_value(TRUST_KEY, session_id=session_id, app=app) if session_id else None
    return server_setting() if own is None else UnattendedTrust(own)


def setting_in(metadata: Mapping[str, Any]) -> UnattendedTrust:
    """The value a session will have that is being made with ``metadata``."""

    from clio_agent.gact.session_settings import (  # noqa: PLC0415
        ELIGIBLE,
        SESSION_SETTINGS_KEY,
    )

    own = (metadata.get(SESSION_SETTINGS_KEY) or {}).get(TRUST_KEY)
    if own is None or ELIGIBLE[TRUST_KEY].locked_by(own):
        return server_setting()
    return UnattendedTrust(own)


def nobody_there(app: Any, session_id: str, *, approval_mode: str | None = None) -> str:
    """Why nobody is there to answer in a conversation, or ``""``: a person is asked.

    Args:
        app: The running application.
        session_id: The conversation; empty where there is none, and a person looks at what asks.
        approval_mode: The mode the call was accepted with, where it is not the conversation's.
    """

    if not session_id:
        return ""
    if is_unattended(app, session_id):
        return REASON_NO_PERSON
    if approval_mode is None:
        from clio_agent.gact.code_mode import grants  # noqa: PLC0415

        approval_mode = grants.approval_mode(app.state.sessions.get(session_id))
    return REASON_BYPASS if approval_mode == _BYPASS else ""


def what_now(app: Any, session_id: str, *, approval_mode: str | None = None) -> UnattendedTrust:
    """What becomes of a question of trust in a conversation; nothing is recorded.

    ``ask`` where a person is there, and where the setting has the question wait for one.
    """

    if not nobody_there(app, session_id, approval_mode=approval_mode):
        return UnattendedTrust.ask
    return setting_of(app, session_id)


def answer_alone(
    app: Any, session_id: str, question: TrustQuestion, *, approval_mode: str | None = None
) -> UnattendedTrust:
    """:func:`what_now` for ``question``, with an answer nobody gave recorded on the run."""

    answer = what_now(app, session_id, approval_mode=approval_mode)
    answer = _stricter(answer, question, nobody_there(app, session_id, approval_mode=approval_mode))
    record(app, session_id, question, answer, approval_mode=approval_mode)
    return answer


def _stricter(answer: UnattendedTrust, question: TrustQuestion, nobody: str) -> UnattendedTrust:
    """``answer`` with what the behavior says of its own question.

    It can only turn a yes nobody gave into a question or a refusal. A person can be reached in
    a conversation on bypass, so ``always`` asks there; in a script's run nobody can be, so
    ``unattended`` decides. A managed policy's value holds over both.
    """

    from clio_agent.policy.loader import locked_keys  # noqa: PLC0415

    if answer is not UnattendedTrust.accept or TRUST_KEY in locked_keys():
        return answer
    if nobody == REASON_BYPASS and question.always:
        return UnattendedTrust.ask
    if nobody == REASON_NO_PERSON and question.unattended is Unattended.deny:
        return UnattendedTrust.refuse
    return answer


def record(
    app: Any,
    session_id: str,
    question: TrustQuestion,
    answer: UnattendedTrust,
    *,
    approval_mode: str | None = None,
) -> None:
    """Keep an answer nobody gave with the run, and say so in the trace.

    The same answer to the same question is one row, with how many times it was given.
    """

    if answer is UnattendedTrust.ask:
        return
    reason = nobody_there(app, session_id, approval_mode=approval_mode)
    root = run_root(app, session_id)
    if root is None or not reason:
        return
    now = datetime.now(UTC).isoformat()
    same = {
        "about": question.about.value,
        "subject": question.subject[:500],
        "question": question.question.strip()[:500],
        "plugin": question.plugin,
        "hook": question.hook,
        "answer": answer.value,
        "reason": reason,
        "session_id": session_id,
    }
    with _LOCK:
        kept = app.state.sessions.get(root.id)
        rows = [dict(row) for row in ((kept.metadata or {}) if kept else {}).get(ANSWERS_KEY) or []]
        row = next((row for row in rows if same.items() <= row.items()), None)
        if row is None:
            rows.append({**same, "at": now, "last_at": now, "times": 1})
        else:
            row.update(last_at=now, times=row["times"] + 1)
        app.state.sessions.update(root.id, metadata_patch={ANSWERS_KEY: rows})
    if row is not None:
        return
    logger.warning(
        "trust answered with nobody there run=%s about=%s subject=%r plugin=%s answer=%s reason=%s",
        *(root.id, question.about, same["subject"], question.plugin, answer, reason),
    )
    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

    said = "Accepted" if answer is UnattendedTrust.accept else "Refused"
    _emit_semantic_event(
        app,
        session_id,
        EVENT_TYPE,
        status="completed",
        summary=f"{said} with nobody there: {question.question or same['subject']}",
        actor={"role": "policy"},
        subject={"about": question.about.value, "name": same["subject"]},
        payload={**same, "at": now},
    )


def answers(app: Any, session_id: str) -> list[dict[str, Any]]:
    """The questions of trust of the run ``session_id`` is on that nobody was asked, oldest
    first."""

    root = run_root(app, session_id)
    return [dict(row) for row in ((root.metadata or {}) if root else {}).get(ANSWERS_KEY) or []]


def accepted(app: Any, session_id: str, about: TrustAbout, plugin: str) -> list[str]:
    """What was accepted for ``plugin`` in the script's run ``session_id`` is on, while its
    setting still accepts. In a conversation it is kept with the plugin instead."""

    if not session_id or not is_unattended(app, session_id):
        return []
    if setting_of(app, session_id) is not UnattendedTrust.accept:
        return []
    return [
        str(row["subject"])
        for row in answers(app, session_id)
        if (row["about"], row["plugin"], row["answer"]) == (about, plugin, UnattendedTrust.accept)
    ]


def refused_message(what: str) -> str:
    """What the agent or a plugin reads of ``what`` the setting refused."""

    return (
        f"{REASON_REFUSED}: {what} was not allowed: nobody is there to ask, and only a "
        "person could allow it here. Go on without it."
    )


__all__ = [
    "EVENT_TYPE",
    "REASON_BYPASS",
    "REASON_REFUSED",
    "TRUST_ENV",
    "TRUST_KEY",
    "TrustAbout",
    "TrustQuestion",
    "accepted",
    "answer_alone",
    "answers",
    "check_setting",
    "nobody_there",
    "record",
    "refused_message",
    "server_setting",
    "setting_in",
    "setting_of",
    "what_now",
]
