"""A model's view between processes and in the trace: what crosses is its operations.

The view goes to a hook whole. What comes back, and what the trace keeps, is the list of
operations: made again on CLIO's own view, they give the view the hook made. So the content of
pictures, and the provider's proofs of what the model thought, never leave the server.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Annotated, Any

from pydantic import Field, TypeAdapter, ValidationError

from clio.hooks.view import (
    Append,
    Drop,
    ModelView,
    Replace,
    SetArguments,
    SetText,
    TextPart,
    ToolResultPart,
    ViewChange,
    ViewError,
    ViewRole,
)
from clio_agent.hooks._events import WireError

_CHANGES: TypeAdapter[list[ViewChange]] = TypeAdapter(
    list[Annotated[Drop | SetText | SetArguments | Replace | Append, Field(discriminator="op")]]
)


def changes_to_json(changes: Iterable[ViewChange]) -> list[dict[str, Any]]:
    """Operations of a view as JSON data."""

    return _CHANGES.dump_python(list(changes), mode="json", fallback=str)


def changes_from_json(data: Any) -> tuple[ViewChange, ...]:
    """The operations :func:`changes_to_json` wrote.

    Raises:
        WireError: They are not operations of a view.
    """

    try:
        return tuple(_CHANGES.validate_python(data))
    except ValidationError as exc:
        raise WireError(f"these are not changes to a view: {exc}") from exc


def with_messages(view: ModelView, messages: Sequence[Mapping[str, Any]]) -> ModelView:
    """``view`` with the ``messages`` of a released ``request_patch``.

    A released hook gives every message back as ``{"role", "content"}`` text. When the list
    has the messages of the view in their order, each one's text is set and everything that is
    not text stays: calls, results, pictures. A list of another length stands for the whole
    conversation, so its messages take the place of the view's.

    Raises:
        ViewError: The messages cannot be a request.
    """

    given = [
        (str(row.get("role") or ViewRole.user), _content(row))
        for row in messages
        if row.get("role") != "system"
    ]
    changes: list[ViewChange] = []
    if [role for role, _ in given] == [str(message.role) for message in view.messages]:
        for message, (_role, content) in zip(view.messages, given, strict=True):
            if content is None or content == message.text:
                continue
            texts = [
                part.id
                for part in message.parts
                if isinstance(part, TextPart) or (isinstance(part, ToolResultPart) and part.text)
            ]
            records = list(dict.fromkeys(texts))
            if len(records) != 1:
                raise ViewError(
                    f"a {message.role} message holds {len(records)} texts, so one text cannot "
                    "take their place: use ev.view.map_text or ev.view.replace"
                )
            changes.append(Replace(records[0], content))
        return view.apply(changes)
    for role, content in given:
        if role not in (ViewRole.user, ViewRole.developer, ViewRole.assistant):
            raise ViewError(f"a new list of messages cannot hold a {role} message")
        changes.append(Append(ViewRole(role), content or ""))
    ids = dict.fromkeys(record for message in view.messages for record in message.ids)
    return view.apply([*changes, Drop(tuple(ids))])


def _content(row: Mapping[str, Any]) -> str | None:
    """The text a message was given, or ``None`` when it was left as the hook got it."""

    content = row.get("content")
    if content is None:
        content = row.get("parts")
    if content is None or isinstance(content, str):
        return content
    return "".join(
        _content(part) or ""
        if part.get("type") == "tool_result"
        else str(part.get("text") or "") * (part.get("type") != "thinking")
        for part in content
        if isinstance(part, Mapping)
    )


__all__ = ["changes_from_json", "changes_to_json", "with_messages"]
