"""Events to JSON and back, for hooks that run in another process.

The JSON has the event's own fields by name and nothing twice: ``payload``, which released
hooks read, is made again from the fields where the event arrives.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import TypeAdapter, ValidationError

from clio.hooks.events import EVENT_OF, HookEvent
from clio.hooks.points import On


class WireError(ValueError):
    """JSON between CLIO and a plugin's process does not have the form it must have."""


_ADAPTERS: dict[type[Any], TypeAdapter[Any]] = {}


def adapter(kind: type[Any]) -> TypeAdapter[Any]:
    """What reads and writes values of ``kind``, made once."""

    if kind not in _ADAPTERS:
        _ADAPTERS[kind] = TypeAdapter(kind)
    return _ADAPTERS[kind]


def event_to_json(event: HookEvent) -> dict[str, Any]:
    """``event`` as JSON data, with its point. A value JSON has no form for becomes its text."""

    data = adapter(type(event)).dump_python(event, mode="json", fallback=str)
    return {"point": str(event.point), **data}


def event_from_json(data: Mapping[str, Any]) -> HookEvent:
    """The event :func:`event_to_json` wrote.

    Raises:
        WireError: It is not one.
    """

    fields = dict(data)
    try:
        return adapter(EVENT_OF[On(fields.pop("point", ""))]).validate_python(fields)
    except (KeyError, ValueError, ValidationError) as exc:
        raise WireError(f"this is not an event of a hook: {exc}") from exc


__all__ = ["WireError", "adapter", "event_from_json", "event_to_json"]
