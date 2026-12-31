"""``turn_start``: what hooks add to a turn's prompt, and the tools they leave out of it.

It fires once a turn, before its system prompt and its list of tools are fixed. Those two are the
front of every request, so changing them throws the provider's prompt cache of the whole
conversation away. What hooks want of them is therefore compared with what the model was told
already, and a hook that says the same as last turn costs nothing. Something new reaches the model
as the setting :data:`APPLY_KEY` says, the same three ways as a change of plugins
(:mod:`clio_agent.gact.agents.prompt_basis`):

* ``note``, the default: a note beside the message states it, and the cached prompt stays as it is;
* ``now``: the prompt and the list are changed, and the cache is written again;
* ``compact``: they change with the next compaction, which starts the cache anew anyway.

At the start of a conversation, and after its prompt was rebuilt, there is no cache to keep and
they are always changed in place. A section goes after everything else in the prompt. A tool that
is left out is refused from this turn on, however the model is told. One that comes back is listed
again at once, since most models call only what is listed.

What is only added, with no section, is read beside the message, and is written once for as long
as it stays the same.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from clio.hooks import On
from clio.hooks.actions import Add
from clio.hooks.events import TurnStartEvent
from clio.hooks.words import ChangeField
from clio_agent.errors import ClioError
from clio_agent.hooks import _waiting, engine
from clio_agent.hooks._conversation import HOOK_DENIED, name_of
from clio_agent.hooks._outcome import HookOutcome
from clio_agent.hooks.prompt_source import source_of, typed_text
from clio_agent.injections import fired
from clio_agent.injections.marks import said_by

if TYPE_CHECKING:
    from clio_agent.gact.turn_state import TurnState


class Apply(StrEnum):
    """How something new for the prompt or the list of tools reaches the model."""

    note = "note"
    now = "now"
    compact = "compact"


#: The run setting that says so, of a conversation and of the server.
APPLY_KEY = "hooks.turn_start"

#: The note when hooks want what the prompt was built with again.
_AS_BEFORE = (
    "Your instructions and your tools are as they were at first: what was said here about them "
    "since no longer applies."
)

#: What the running program carries: the refused tools, by who left them out, and the text and the
#: tools the prompt and the list were built with. The names are those of its other settings.
LEFT_OUT_ATTR = "_clio_left_out"
HIDDEN_ATTR = "_clio_hidden"
SECTIONS_ATTR = "_clio_hook_sections"
#: The note the model was told with, which a compaction in the turn would lose.
NOTE_ATTR = "_clio_hook_note"


@dataclass(frozen=True)
class Shape:
    """What hooks have a turn's prompt say, and its tools leave out."""

    #: ``(heading, text, the behavior's name)`` of each section, in their order.
    sections: tuple[tuple[str, str, str], ...] = ()
    left_out: tuple[str, ...] = ()

    @classmethod
    def of(cls, value: Any) -> Shape:
        """The shape :meth:`to_json` wrote."""

        given = value if isinstance(value, Mapping) else {}
        return cls(
            tuple((str(a), str(b), str(c)) for a, b, c in given.get("sections") or ()),
            tuple(map(str, given.get("left_out") or ())),
        )

    def to_json(self) -> dict[str, Any]:
        """As the conversation keeps it."""

        return {"sections": [list(row) for row in self.sections], "left_out": list(self.left_out)}

    def text(self) -> str:
        """The sections, as the prompt has them."""

        return "\n\n".join(f"## {head}\n\nFrom {by}:\n{text}" for head, text, by in self.sections)


class TurnRefused(ClioError):
    """A hook on the turn's start failed, and it stops what it is about when it does."""

    def __init__(self, reason: str, by: str) -> None:
        super().__init__(reason, error_type=HOOK_DENIED, details={"behavior": by})


def check_apply(value: Any, _unattended: bool = False) -> str:
    """A value of :data:`APPLY_KEY`.

    Raises:
        ValueError: It is none.
    """

    try:
        return str(Apply(str(value).strip().lower()))
    except ValueError:
        raise ValueError(f"takes {', '.join(Apply)}, not {value!r}") from None


def server_apply() -> str:
    """The server's own value."""

    from clio_agent import conf  # noqa: PLC0415 - app layer

    given = conf.resolve(
        "hooks.turn_start", env="CLIO_HOOKS_TURN_START", default="note", cast=conf.as_str
    )
    return check_apply(given)


def _apply_of(app: Any, session_id: str) -> Apply:
    from clio_agent.gact.session_settings import session_value  # noqa: PLC0415 - app layer

    own = session_value(APPLY_KEY, session_id=session_id, app=app)
    return Apply(own) if own else Apply(server_apply())


def begin(state: TurnState, module: Any) -> None:
    """Fire ``turn_start`` for the turn, and shape the agent ``module`` that runs it.

    Raises:
        TurnRefused: A hook that fails closed failed.
    """

    app, sid = state.app, state.sid
    dispatcher = engine.installed()
    told = _waiting.told(app.state.sessions, sid)
    due = dispatcher is not None and dispatcher.runs_on(On.turn_start, sid)
    if not due and not told:
        return
    program = _program(module)
    names = tuple(name for name in getattr(program, "tools", {}) or {} if name != "submit")
    wanted, added = Shape(), ""
    adders: list[dict[str, str]] = []
    if due:
        outcome = _fire(state, names, narrows=program is not None)
        wanted = _wanted(names, outcome)
        adds = [(t.name, t.action) for t in outcome.taken if isinstance(t.action, Add)]
        # An agent with a flow of its own reads the sections beside the message too.
        adders = [name for name, add in adds if program is None or not add.section]
        added = "\n".join(add.text for _name, add in adds if not add.section)
    if program is None:
        # The agent has a flow of its own: what hooks say is read beside the message.
        added = "\n\n".join(filter(None, (wanted.text(), added)))
        wanted = Shape()
    kept, note = _deliver(app, sid, told, wanted)
    if added and (digest := _digest(added)) != kept.get("added"):
        kept["added"] = digest
        state.injections += _waiting.as_injection(said_by(added, adders))
    if note:
        state.injections.append(("hook", _again(note, kept)))
    if program is not None:
        _shape(module, program, wanted, Shape.of(kept["prompt"]))
        said = _in_note(wanted, Shape.of(kept["prompt"]))
        object.__setattr__(program, NOTE_ATTR, _again(said, kept) if said else "")
    if kept != dict(told):
        _waiting.keep_told(app.state.sessions, sid, kept if _says_anything(kept) else None)


def _fire(state: TurnState, names: tuple[str, ...], *, narrows: bool) -> HookOutcome:
    from clio_agent.lm.model_said import raise_if_stopped  # noqa: PLC0415 - app layer

    outcome = engine.fire(
        On.turn_start,
        TurnStartEvent(
            session_id=state.sid,
            turn_id=state.turn_id,
            cwd=str(getattr(state.sess, "workspace_root", "") or ""),
            prompt=typed_text(state) or state.user_text,
            message_id=state.user_msg.id,
            source=source_of(state.app, state.sid, state.user_msg),
            tools=names,
        ),
        state.turn_cancel_event,
        lacks=frozenset() if narrows else frozenset({ChangeField.tools}),
    )
    raise_if_stopped(outcome)
    if outcome.denied is not None:
        raise TurnRefused(outcome.denied.reason, name_of(outcome.ended))
    return outcome


def _wanted(names: tuple[str, ...], outcome: HookOutcome) -> Shape:
    event = outcome.event
    assert isinstance(event, TurnStartEvent)
    sections = [
        (taken.action.section, taken.action.text, name_of(taken))
        for taken in outcome.taken
        if isinstance(taken.action, Add) and taken.action.section
    ]
    return Shape(tuple(sections), tuple(n for n in names if n not in event.tools))


def _deliver(
    app: Any, sid: str, told: Mapping[str, Any], wanted: Shape
) -> tuple[dict[str, Any], str]:
    """``(what is told now, the note that tells it)``, from what was told before.

    ``prompt`` is what the cached prompt and list were built with, ``said`` what the model knows
    by the prompt and the notes after it, and ``notes`` counts them.
    """

    kept = {"notes": 0, **told}
    apply = _apply_of(app, sid)
    if "prompt" in told:
        built = Shape.of(told["prompt"])
        said = Shape.of(told["said"])
        # A tool that comes back is listed again, whatever that does to the cache.
        listed = tuple(name for name in built.left_out if name in wanted.left_out)
        built = replace(built, left_out=listed)
    elif told.get("rebuilt") or not _answered_before(app, sid):
        built = said = wanted
    else:
        built = said = Shape()
    note = ""
    if apply is Apply.now:
        built = said = wanted
    elif apply is Apply.note and wanted != said:
        note = _in_note(wanted, built) or _AS_BEFORE
        kept["notes"] += 1
        said = wanted
    kept |= {"prompt": built.to_json(), "said": said.to_json()}
    kept.pop("rebuilt", None)
    return kept, note


def _answered_before(app: Any, sid: str) -> bool:
    """Whether a request of the conversation has gone out, so that a provider may have it.

    What a command showed is a row of the agent's too, and no model gave it.
    """

    from clio_agent.gact.command_presentation import is_command_result  # noqa: PLC0415

    return any(
        row.role == "assistant" and not is_command_result(row)
        for row in app.state.messages.get(sid, [])
    )


def _in_note(wanted: Shape, built: Shape) -> str:
    """What the note says where the prompt was built with ``built``; empty: they agree."""

    said = []
    if wanted.sections != built.sections:
        gone = [head for head, *_ in built.sections if head not in {h for h, *_ in wanted.sections}]
        if gone:
            said.append(f"These sections of your instructions no longer apply: {', '.join(gone)}.")
        new = tuple(row for row in wanted.sections if row not in built.sections)
        if new:
            said.append(
                "Your instructions have these sections from now on, in the place of any with the "
                f"same heading:\n\n{Shape(new).text()}"
            )
    out = [name for name in wanted.left_out if name not in built.left_out]
    if out:
        said.append(
            f"These tools are not available now, and calls to them are refused: {', '.join(out)}."
        )
    return "\n\n".join(said)


def _again(text: str, kept: Mapping[str, Any]) -> Any:
    """The note, recorded once however often it is offered."""

    note = fired(text)
    note.firing_id = f"turn_start:{kept['notes']}:{_digest(text)}"
    return note


def _digest(value: str) -> str:
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()[:16]


def _says_anything(kept: Mapping[str, Any]) -> bool:
    shapes = (Shape.of(kept.get("prompt")), Shape.of(kept.get("said")))
    return bool(kept.get("added")) or any(shape != Shape() for shape in shapes)


def _program(module: Any) -> Any:
    """The agent loop's program of ``module``, or ``None`` where it runs a flow of its own."""

    flow = (getattr(getattr(module, "agent_def", None), "metadata", None) or {}).get("flow") or {}
    if str(flow.get("id") or "react") != "react":
        return None
    program = getattr(module, "program", None)
    return program if hasattr(program, "tools") else getattr(program, "program", None)


def _shape(module: Any, program: Any, wanted: Shape, built: Shape) -> None:
    object.__setattr__(program, LEFT_OUT_ATTR, frozenset(wanted.left_out))
    object.__setattr__(program, HIDDEN_ATTR, frozenset(built.left_out))
    object.__setattr__(program, SECTIONS_ATTR, built.text())
    module.system_prompt = with_sections(program, module.system_prompt)


def with_sections(program: Any, system_prompt: str) -> str:
    """``system_prompt`` with the sections the running ``program`` was given at its end."""

    sections = getattr(program, SECTIONS_ATTR, "")
    return "\n\n".join(filter(None, (system_prompt, sections)))


def left_out(program: Any) -> frozenset[str]:
    """The tools hooks left out of the turn: a call to one is refused."""

    return getattr(program, LEFT_OUT_ATTR, None) or frozenset()


def hidden(program: Any) -> frozenset[str]:
    """Those of them that are not listed either."""

    return getattr(program, HIDDEN_ATTR, None) or frozenset()


def say_again(loop: Any) -> None:
    """After a compaction in the turn, which took the note with it: tell the model once more."""

    if note := getattr(loop.agent, NOTE_ATTR, ""):
        loop.recorder.injections([("hook", note)])


def prompt_rebuilt(app: Any, session_id: str) -> None:
    """The conversation's cached prompt is gone: the next turn's is built with what hooks want."""

    told = _waiting.told(app.state.sessions, session_id)
    if told:
        _waiting.keep_told(
            app.state.sessions, session_id, {"notes": told["notes"], "rebuilt": True}
        )


__all__ = [
    "APPLY_KEY",
    "Apply",
    "TurnRefused",
    "begin",
    "check_apply",
    "hidden",
    "left_out",
    "prompt_rebuilt",
    "say_again",
    "server_apply",
    "with_sections",
]
