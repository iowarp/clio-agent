"""Where a request to a model belongs, and what a person is told hooks did with it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from clio.hooks.events import BeforeModelEvent
from clio.hooks.view import Append, Drop, SetArguments
from clio_agent.hooks import HookOutcome
from clio_agent.hooks._conversation import name_of


def where() -> dict[str, Any]:
    """The conversation, the turn and the folder a request belongs to."""

    from clio_agent.gact import context  # noqa: PLC0415

    sid = context.active_session_id() or ""
    sessions = getattr(getattr(context.active_app(), "state", None), "sessions", None)
    session = sessions.get(sid) if sid and sessions is not None else None
    folder = str(getattr(session, "workspace_root", "") or "")
    return {"session_id": sid, "turn_id": context.active_turn_id() or "", "cwd": folder}


def raise_if_stopped(outcome: HookOutcome) -> None:
    if not outcome.stopped:
        return
    from clio_agent.errors import CancellationError  # noqa: PLC0415
    from clio_agent.gact import context  # noqa: PLC0415

    if context.active_session_id():
        from clio_agent.gact.agents.clio_react import _turn_cancelled  # noqa: PLC0415

        raise _turn_cancelled()
    raise CancellationError("the turn was stopped while a hook looked at a request")


def names_of(outcome: HookOutcome, applied: str) -> tuple[str, ...]:
    """The behaviors whose action of this kind counted."""

    found = [r.title or r.plugin or r.hook for r in outcome.records if applied in r.applied]
    return tuple(dict.fromkeys(found))


def who(outcome: HookOutcome, applied: str) -> list[dict[str, str]]:
    """The same behaviors as the transcript names them."""

    return [record.name for record in outcome.records if applied in record.applied]


def what_changed(before: BeforeModelEvent, after: BeforeModelEvent, outcome: HookOutcome) -> str:
    """What changed in a request, in words."""

    made = after.view.changes[len(before.view.changes) :]
    left_out = sum(len(change.ids) for change in made if isinstance(change, Drop))
    added = sum(isinstance(change, Append) for change in made)
    calls = sum(isinstance(change, SetArguments) for change in made)
    texts = len(made) - sum(isinstance(change, Drop | Append) for change in made) - calls
    said = [
        _count(texts, "piece of text", "pieces of text", "replaced"),
        _count(calls, "earlier call", "earlier calls", "replaced"),
        _count(left_out, "record", "records", "left out"),
        _count(added, "message", "messages", "added"),
    ]
    for name, value in after.params.items():
        if name not in before.params or before.params[name] != value:
            said.append(f"{name} set to {value}")
    names = ", ".join(names_of(outcome, "change"))
    return ", ".join(filter(None, said)) + (f" (by {names})" if names else "")


def _count(number: int, one: str, many: str, done: str) -> str:
    return f"{number} {one if number == 1 else many} {done}" if number else ""


def marked(reason: str) -> str:
    from clio_agent.tools.harness_notes import HOOK_MARKER  # noqa: PLC0415

    return f"{HOOK_MARKER}{reason}"


def _in_a_turn() -> bool:
    """Whether a turn runs here whose message can show something."""

    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.tool_observer import _session_turn_transcript  # noqa: PLC0415

    app, sid = context.active_app(), context.active_session_id()
    if app is None or not sid or not context.active_turn_id():
        return False
    return _session_turn_transcript(app, sid) is not None


def show(piece: str, by: Iterable[Mapping[str, str]] = (), **variables: Any) -> None:
    """Show what the hooks ``by`` did to a request, as the reminder ``hook_<piece>`` words it.

    Nothing is shown for a request outside a turn (a title): the trace has every run of a hook.
    """

    if not _in_a_turn():
        return
    from clio_agent.gact.injection_parts import emit_injection  # noqa: PLC0415
    from clio_agent.injections.marks import said_by  # noqa: PLC0415
    from clio_agent.tools.harness_notes import hook_note  # noqa: PLC0415

    emit_injection("hook", said_by(hook_note(piece, **variables), by))


def notice(source: str, text: str, *, once: str = "", **metadata: Any) -> None:
    """Show ``text`` in the turn. With ``once``, the same again adds no second row.

    What behaviors did also says ``by``, their names, and the ``reason`` one gave
    (:data:`~clio_agent.gact.protocol.v3.message.BEHAVIOR_NOTICE_KEYS`): a client writes the
    sentence from those in the person's language.
    """

    if not _in_a_turn():
        return
    from clio_agent.gact.model_notices import post_repeated_model_notice  # noqa: PLC0415

    post_repeated_model_notice(str(source), once, lambda _tries: text, **metadata)


__all__ = [
    "marked",
    "name_of",
    "names_of",
    "notice",
    "raise_if_stopped",
    "show",
    "what_changed",
    "where",
]
