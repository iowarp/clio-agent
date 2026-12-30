"""A request to a model as a view, and a view's changes made on the request again.

A request comes in two forms: the agent loop's typed one, whose messages hold parts, and the
list of ``{"role", "content"}`` a module of the engine sends. Both become the
:class:`~clio.hooks.view.ModelView` hooks get. What hooks changed is then made on the request
itself, part by part, so a picture's bytes and everything a hook left alone stay as they were.
What a provider added to a part it wrote goes when the part was changed. A thought that came
with its provider's proof is left out when its text was changed, since the proof no longer fits
and that provider takes none without it; one that never had a proof is sent with its new text.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from clio.hooks.view import (
    MediaKind,
    MediaPart,
    ModelView,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
    ViewMessage,
    ViewPart,
    ViewRole,
    ViewTool,
)

_ADDED = "added:"


def view_of(messages: Sequence[Any], *, system: str = "", tools: Sequence[Any] = ()) -> ModelView:
    """``messages`` as a view. System messages among them are the view's ``system``.

    Every part of a message has the message's id; a call and a result have one of their own.

    Raises:
        ViewError: They cannot be a request.
    """

    systems = [system] if system else []
    found: list[ViewMessage] = []
    for number, message in enumerate(messages):
        role = str(_get(message, "role") or ViewRole.user)
        parts = _parts(message)
        if role == "system":
            systems.append("".join(str(_get(part, "text") or "") for part in parts))
            continue
        shown = tuple(_shown(part, f"m{number}", place) for place, part in enumerate(parts))
        found.append(ViewMessage(ViewRole(role), shown))
    return ModelView(tuple(found), "\n\n".join(systems), tuple(map(_tool, tools)))


def rebuilt(
    messages: Sequence[Any],
    before: ModelView,
    after: ModelView,
    added: Callable[[str, str], Any],
) -> list[Any]:
    """``messages`` with what changed from the view ``before`` to ``after``.

    ``before`` is :func:`view_of` of the same messages. ``added`` makes a message of a role and
    its text, for one a hook put at the end.
    """

    shown = iter(before.messages)
    pairs = {
        number: (message, next(shown).parts)
        for number, message in enumerate(messages)
        if _get(message, "role") != "system"
    }
    made = [message for number, message in enumerate(messages) if number not in pairs]
    for changed in after.messages:
        first = changed.parts[0].id
        if first.startswith(_ADDED):
            made.append(added(str(changed.role), changed.text))
            continue
        message, parts = pairs[int(first[1:].partition(".")[0])]
        if changed.parts == parts:
            made.append(message)
        elif (kept := _merged(_parts(message), parts, changed.parts)) or not _parts(message):
            made.append(_with_parts(message, kept))
    return made


def _get(value: Any, name: str) -> Any:
    return value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)


def _parts(message: Any) -> Sequence[Any]:
    """A message's parts. Text for its whole content is one text part."""

    for name in ("parts", "content"):
        found = _get(message, name)
        if isinstance(found, str) or (found is None and name == "content"):
            return ({"type": "text", "text": found or ""},)
        if found is not None:
            return tuple({"type": "text", "text": p} if isinstance(p, str) else p for p in found)
    return ()


def _shown(part: Any, record: str, place: int) -> ViewPart:
    kind = str(_get(part, "type") or "")
    if kind == "text":
        return TextPart(record, str(_get(part, "text") or ""))
    if kind == "thinking":
        signed = bool(_get(part, "continuation"))
        return ThinkingPart(record, str(_get(part, "text") or ""), signed)
    if kind == "tool_call":
        return ToolCallPart(
            f"{record}.{place}",
            str(_get(part, "id") or ""),
            str(_get(part, "name") or ""),
            dict(_get(part, "input") or {}),
        )
    if kind == "tool_result":
        own = f"{record}.{place}"
        content = tuple(_shown(item, own, 0) for item in _get(part, "content") or ())
        return ToolResultPart(
            own,
            str(_get(part, "id") or ""),
            str(_get(part, "name") or ""),
            tuple(item for item in content if isinstance(item, TextPart | MediaPart)),
            bool(_get(part, "is_error")),
        )
    media = kind.removesuffix("_url").removeprefix("input_")
    return MediaPart(
        record,
        MediaKind(media) if media in frozenset(MediaKind) else MediaKind.binary,
        str(_get(part, "media_type") or ""),
        str(_get(part, "name") or ""),
    )


def _tool(tool: Any) -> ViewTool:
    said = _get(tool, "function") or tool
    return ViewTool(
        str(_get(said, "name") or ""),
        str(_get(said, "description") or ""),
        dict(_get(said, "parameters") or {}),
    )


def _merged(
    originals: Sequence[Any], before: Sequence[ViewPart], after: Sequence[ViewPart]
) -> list[Any]:
    """The original parts that are still in ``after``, each with its change."""

    waiting = iter(zip(originals, before, strict=True))
    made: list[Any] = []
    for part in after:
        original, was = next(
            pair for pair in waiting if pair[1].id == part.id and pair[1].type == part.type
        )
        if part == was:
            made.append(original)
        elif isinstance(part, TextPart):
            made.append(_with(original, text=part.text))
        elif isinstance(part, ThinkingPart):
            if part.text and isinstance(was, ThinkingPart) and not was.signed:
                made.append(_with(original, text=part.text))
        elif isinstance(part, ToolCallPart):
            made.append(_with(original, input=dict(part.arguments)))
        elif isinstance(part, ToolResultPart) and isinstance(was, ToolResultPart):
            content = _merged(_get(original, "content"), was.content, part.content)
            made.append(_with(original, content=content))
    return made


def _with(part: Any, **changes: Any) -> Any:
    if isinstance(part, Mapping):
        return {**part, **changes}
    changes = {k: tuple(v) if isinstance(v, list) else v for k, v in changes.items()}
    return dataclasses.replace(part, **changes, continuation=())


def _with_parts(message: Any, parts: list[Any]) -> Any:
    if not isinstance(message, Mapping):
        return dataclasses.replace(message, parts=tuple(parts), continuation=())
    if isinstance(message.get("content"), str) or "parts" not in message:
        content = message.get("content")
        whole = "".join(str(_get(part, "text") or "") for part in parts)
        return {**message, "content": whole if isinstance(content, str | None) else parts}
    return {**message, "parts": parts}


__all__ = ["rebuilt", "view_of"]
