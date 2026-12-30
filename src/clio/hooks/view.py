"""What the model is about to see: ``ev.view`` of a ``before_model`` hook.

A :class:`ModelView` is the request as typed messages. Each message holds parts that keep
their kind, and each part carries the id of its record in the conversation's context.
A view is never changed in place: every operation gives a new one::

    @hook(On.before_model, title="Hide patient ids", may=[Power.change], fail_closed=True)
    def hide_patient_ids(ev):
        return hook.change(view=ev.view.map_text(lambda text: PATIENT.sub("[id]", text)))

A view remembers its operations (:attr:`ModelView.changes`). Those, and not the messages, are
what a hook's answer carries back and what the trace keeps, so the same request can be made
again. A view a model's provider would refuse cannot be made: a tool's result stays right
after its call, and dropping one drops the other.

The system prompt and the tools can be read here and not changed; ``turn_start`` shapes them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Literal


class ViewError(ValueError):
    """An operation asks for a view that is not possible. The message says why."""


class ViewRole(StrEnum):
    """Who a message is from."""

    user = "user"
    #: CLIO's own additions, a summary included.
    developer = "developer"
    assistant = "assistant"
    #: The results of the calls of the message before it.
    tool = "tool"


class MediaKind(StrEnum):
    """What a media part holds."""

    image = "image"
    document = "document"
    audio = "audio"
    video = "video"
    binary = "binary"


@dataclass(frozen=True)
class TextPart:
    """Text."""

    id: str
    text: str
    type: Literal["text"] = "text"


@dataclass(frozen=True)
class ThinkingPart:
    """What the model thought. ``text`` is empty where the provider keeps it hidden.

    ``signed`` says the provider's own proof goes with it. Changing the text takes that away.
    """

    id: str
    text: str = ""
    signed: bool = False
    type: Literal["thinking"] = "thinking"


@dataclass(frozen=True)
class MediaPart:
    """A picture, a document or another file. Its content is not in the view."""

    id: str
    media: MediaKind
    media_type: str = ""
    name: str = ""
    #: Its size in bytes; 0 when it is not known.
    size: int = 0
    type: Literal["media"] = "media"


@dataclass(frozen=True)
class ToolCallPart:
    """A call the model asked for. ``call_id`` ties it to its result."""

    id: str
    call_id: str
    tool: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    type: Literal["tool_call"] = "tool_call"


@dataclass(frozen=True)
class ToolResultPart:
    """What a call gave back. The parts in ``content`` carry the id of the result."""

    id: str
    call_id: str
    tool: str = ""
    content: tuple[TextPart | MediaPart, ...] = ()
    is_error: bool = False
    type: Literal["tool_result"] = "tool_result"

    @property
    def text(self) -> str:
        """The text of the result."""

        return "".join(part.text for part in self.content if isinstance(part, TextPart))


type ViewPart = TextPart | ThinkingPart | MediaPart | ToolCallPart | ToolResultPart

_PARTS_OF: dict[ViewRole, tuple[type[Any], ...]] = {
    ViewRole.user: (TextPart, MediaPart),
    ViewRole.developer: (TextPart, MediaPart),
    ViewRole.assistant: (TextPart, ThinkingPart, MediaPart, ToolCallPart),
    ViewRole.tool: (ToolResultPart,),
}


@dataclass(frozen=True)
class ViewMessage:
    """One message of the request."""

    role: ViewRole
    parts: tuple[ViewPart, ...]

    @property
    def text(self) -> str:
        """The text of the message, without what the model thought."""

        return "".join(
            part.text for part in self.parts if isinstance(part, TextPart | ToolResultPart)
        )

    @property
    def ids(self) -> tuple[str, ...]:
        """The records the message is made of, each once."""

        return tuple(dict.fromkeys(part.id for part in self.parts))


@dataclass(frozen=True)
class ViewTool:
    """A tool the model is offered."""

    name: str
    description: str = ""
    parameters: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Drop:
    """Leave these records out."""

    ids: tuple[str, ...]
    op: Literal["drop"] = "drop"


@dataclass(frozen=True)
class SetText:
    """New text for one text of a record: the ``index``-th of its texts, or of its thoughts."""

    id: str
    text: str
    index: int = 0
    part: Literal["text", "thinking"] = "text"
    op: Literal["set_text"] = "set_text"


@dataclass(frozen=True)
class SetArguments:
    """New arguments for a call, as the model reads its own earlier call."""

    id: str
    arguments: Mapping[str, Any]
    op: Literal["set_arguments"] = "set_arguments"


@dataclass(frozen=True)
class Replace:
    """One text in place of all the texts of a record."""

    id: str
    text: str
    op: Literal["replace"] = "replace"


@dataclass(frozen=True)
class Append:
    """A message after all the others."""

    role: ViewRole
    text: str
    op: Literal["append"] = "append"


type ViewChange = Drop | SetText | SetArguments | Replace | Append


@dataclass(frozen=True)
class ModelView:
    """The request a model is about to get.

    Attributes:
        messages: The messages, the oldest first.
        system: The system prompt.
        tools: The tools the model is offered.
        changes: The operations that made this view from the one CLIO built, in order.
    """

    messages: tuple[ViewMessage, ...]
    system: str = ""
    tools: tuple[ViewTool, ...] = ()
    changes: tuple[ViewChange, ...] = ()

    def __post_init__(self) -> None:
        _check(self.messages)

    def map_text(self, change: Callable[[str], str]) -> ModelView:
        """Every text the model reads, passed through ``change``.

        That is the messages, the results of tools, what the model wrote and thought before,
        and the texts inside the arguments of its calls (the names of arguments stay). The
        content of pictures and documents is not text: ``drop`` them where they matter.
        """

        found: list[ViewChange] = []
        seen: dict[tuple[str, str], int] = {}
        for part in _leaves(self.messages):
            if isinstance(part, TextPart | ThinkingPart):
                index = seen.get((part.id, part.type), 0)
                seen[part.id, part.type] = index + 1
                text = _changed_text(change, part.text)
                if text != part.text:
                    found.append(SetText(part.id, text, index, part.type))
            elif isinstance(part, ToolCallPart):
                arguments = _map_strings(part.arguments, change)
                if arguments != part.arguments:
                    found.append(SetArguments(part.id, arguments))
        return self.apply(found)

    def drop(self, ids: str | Iterable[str]) -> ModelView:
        """The view without these records.

        A call goes with its result and a result with its call.
        """

        return self.apply([Drop((ids,) if isinstance(ids, str) else tuple(ids))])

    def replace(self, id: str, text: str) -> ModelView:  # noqa: A002 - the plan's name
        """The view with ``text`` as the text of one record: a message or a tool's result."""

        return self.apply([Replace(id, text)])

    def append(self, role: ViewRole, text: str) -> ModelView:
        """The view with one more message at its end, from the user or from CLIO."""

        role = ViewRole(role)
        if role not in (ViewRole.user, ViewRole.developer):
            raise ViewError(f"a message can be added as user or developer, not as {role}")
        return self.apply([Append(role, text)])

    def apply(self, changes: Iterable[ViewChange]) -> ModelView:
        """The view with ``changes`` made in order. The result is checked once, at the end.

        Raises:
            ViewError: One names a record the view does not have, or a provider would refuse
                what they lead to.
        """

        made = tuple(changes)
        if not made:
            return self
        messages = self.messages
        for number, change in enumerate(made, start=len(self.changes)):
            messages = _apply(messages, change, number)
        _check_result(self.messages, messages)
        return replace(self, messages=messages, changes=(*self.changes, *made))

    def changes_since(self, earlier: ModelView) -> tuple[ViewChange, ...]:
        """The operations that made this view from ``earlier``.

        Raises:
            ViewError: This view was not made from it with a view's own operations.
        """

        count = len(earlier.changes)
        made = self.changes[count:]
        if self.changes[:count] != earlier.changes or earlier.apply(made) != self:
            raise ViewError(
                "this view was not made from the one the hook was given: change that one with "
                "map_text, drop, replace and append"
            )
        return made


def _leaves(messages: Sequence[ViewMessage]) -> Iterator[ViewPart]:
    """Every part, with the parts of a result in place of the result."""

    for message in messages:
        for part in message.parts:
            if isinstance(part, ToolResultPart):
                yield from part.content
            else:
                yield part


def _changed_text(change: Callable[[str], str], text: str) -> str:
    if not text:
        return text
    changed = change(text)
    if not isinstance(changed, str):
        raise TypeError(f"map_text needs a function that returns text; it returned {changed!r}")
    return changed


def _map_strings(value: Any, change: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return _changed_text(change, value)
    if isinstance(value, Mapping):
        return {key: _map_strings(item, change) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_map_strings(item, change) for item in value]
    return value


def _apply(
    messages: tuple[ViewMessage, ...], change: ViewChange, number: int
) -> tuple[ViewMessage, ...]:
    if isinstance(change, Append):
        added = TextPart(f"added:{number}", change.text)
        return (*messages, ViewMessage(change.role, (added,)))
    if isinstance(change, Drop):
        return _drop(messages, set(change.ids))
    return _edit(messages, change)


def _drop(messages: tuple[ViewMessage, ...], ids: set[str]) -> tuple[ViewMessage, ...]:
    parts = [part for message in messages for part in message.parts]
    unknown = ids - {part.id for part in parts}
    if unknown:
        raise ViewError(f"the view has no record {', '.join(sorted(unknown))}")
    calls = {
        part.call_id
        for part in parts
        if isinstance(part, ToolCallPart | ToolResultPart) and part.id in ids
    }
    left: list[ViewMessage] = []
    for message in messages:
        kept = tuple(
            part
            for part in message.parts
            if part.id not in ids
            and not (isinstance(part, ToolCallPart | ToolResultPart) and part.call_id in calls)
        )
        if len(kept) == len(message.parts):
            left.append(message)
        elif _says_something(kept):  # else its thoughts, or an empty text, go with the rest
            left.append(replace(message, parts=kept))
    return tuple(left)


def _says_something(parts: Iterable[ViewPart]) -> bool:
    """There is more than thoughts and empty text."""

    return any(
        bool(part.text) if isinstance(part, TextPart) else not isinstance(part, ThinkingPart)
        for part in parts
    )


def _edit(
    messages: tuple[ViewMessage, ...], change: SetText | SetArguments | Replace
) -> tuple[ViewMessage, ...]:
    """The one record ``change`` names, edited."""

    count = 0
    edited = False

    def leaf(part: ViewPart) -> ViewPart | None:
        nonlocal count, edited
        if part.id != change.id:
            return part
        if isinstance(change, SetArguments):
            if not isinstance(part, ToolCallPart):
                return part
            edited = True
            return replace(part, arguments=change.arguments)
        if isinstance(change, Replace):
            if not isinstance(part, TextPart):
                return part
            first, edited = not edited, True
            return replace(part, text=change.text) if first else None
        if not isinstance(part, TextPart | ThinkingPart) or part.type != change.part:
            return part
        count += 1
        if count - 1 != change.index:
            return part
        edited = True
        if isinstance(part, ThinkingPart):
            return replace(part, text=change.text, signed=False)
        return replace(part, text=change.text)

    changed: list[ViewMessage] = []
    for message in messages:
        if change.id not in message.ids:
            changed.append(message)
            continue
        parts: list[ViewPart] = []
        for part in message.parts:
            if isinstance(part, ToolResultPart):
                content = tuple(new for old in part.content if (new := leaf(old)) is not None)
                parts.append(replace(part, content=content))  # type: ignore[arg-type]
            elif (new_part := leaf(part)) is not None:
                parts.append(new_part)
        changed.append(replace(message, parts=tuple(parts)))
    if not edited:
        what = "arguments" if isinstance(change, SetArguments) else "text to change"
        raise ViewError(f"the view has no record {change.id!r} with {what}")
    return tuple(changed)


def _check(messages: Sequence[ViewMessage]) -> None:
    """Raise unless each part is in a message that takes it and each call has its result."""

    if not messages:
        raise ViewError("a view holds at least one message")
    waiting: set[str] = set()
    for message in messages:
        if not message.parts:
            raise ViewError(f"a {message.role} message is empty")
        for part in message.parts:
            if not isinstance(part, _PARTS_OF[ViewRole(message.role)]):
                raise ViewError(f"a {message.role} message cannot hold a {part.type}")
        if message.role != ViewRole.tool:
            if waiting:
                raise ViewError(f"the call {min(waiting)} has no result right after it")
            waiting = {p.call_id for p in message.parts if isinstance(p, ToolCallPart)}
            continue
        for part in message.parts:
            assert isinstance(part, ToolResultPart)
            if part.call_id not in waiting:
                raise ViewError(f"the result {part.call_id} has no call right before it")
            if any(item.id != part.id for item in part.content):
                raise ViewError(f"the parts of the result {part.call_id} must carry its id")
            waiting.discard(part.call_id)
    if waiting:
        raise ViewError(f"the call {min(waiting)} has no result right after it")


def _check_result(before: tuple[ViewMessage, ...], after: tuple[ViewMessage, ...]) -> None:
    """Raise when operations left something no provider takes that was not there before."""

    if not after:
        raise ViewError("nothing would be left of the request")
    if after[0].role == ViewRole.assistant != before[0].role:
        raise ViewError("the request would start with a reply of the model: drop it too")
    if after[-1].role == ViewRole.assistant != before[-1].role:
        raise ViewError("the request would end with a reply of the model: drop it too")
    known = set(map(id, before))
    for message in after:
        if id(message) not in known and not _says_something(message.parts):
            raise ViewError(f"a {message.role} message would be empty: drop {message.ids[0]}")


__all__ = [
    "Append",
    "Drop",
    "MediaKind",
    "MediaPart",
    "ModelView",
    "Replace",
    "SetArguments",
    "SetText",
    "TextPart",
    "ThinkingPart",
    "ToolCallPart",
    "ToolResultPart",
    "ViewChange",
    "ViewError",
    "ViewMessage",
    "ViewPart",
    "ViewRole",
    "ViewTool",
]
