"""The values of ``clio.host`` as data, for the messages between CLIO and a plugin's process.

Both sides load this module: it needs the standard library, pydantic and ``clio`` only. What
crosses is checked against the types of the protocols themselves, so a method added to
:mod:`clio.host` needs nothing here.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from functools import cache
from pathlib import Path
from typing import Any, get_type_hints

from pydantic import TypeAdapter, ValidationError
from pydantic_core import to_jsonable_python

import clio.host
from clio.host import CAPABILITIES, Capability, HostError, HostReason

#: The values of ``session`` that are attributes: they are asked for together, once.
VALUES = "values"
#: A data function's process says which of them it used, once the function is done.
USED = "used"
#: What a started program, and work beside the turn, are asked for: methods the protocols do
#: not have, because in one process they are objects.
PROCESS = ("write", "read_line", "wait", "stop")
BEGIN, STOPPED, SETTLE, PROGRESS = "begin", "stopped", "settle", "progress_of"


@cache
def _hints(function: Any) -> dict[str, Any]:
    names = {**vars(clio.host), "Path": Path, "Any": Any}
    return get_type_hints(function, globalns=names, include_extras=True)


@cache
def _adapter(kind: Any) -> TypeAdapter[Any]:
    return TypeAdapter(kind)


def method(capability: Capability, name: str) -> Any:
    """The method of a protocol.

    Raises:
        HostError: ``invalid`` when there is none with this name.
    """

    found = getattr(CAPABILITIES[capability], name, None)
    if name.startswith("_") or not inspect.isfunction(found):
        raise HostError(HostReason.invalid, f"host.{capability} has no {name!r}")
    return found


def session_values() -> dict[str, Any]:
    """The attributes of ``host.session`` and their types."""

    session = CAPABILITIES[Capability.session]
    return {
        name: _hints(value.fget)["return"]
        for name, value in vars(session).items()
        if isinstance(value, property)
    }


def arguments_of(function: Any, given: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments of a call to ``function`` that came as data.

    Raises:
        HostError: ``invalid`` for one it does not take, or of another kind.
    """

    hints = _hints(function)
    out = {}
    for name, value in given.items():
        if name not in hints or name == "return":
            raise HostError(HostReason.invalid, f"{function.__name__} takes no {name!r}")
        try:
            out[name] = _adapter(hints[name]).validate_python(value)
        except ValidationError as exc:
            raise HostError(HostReason.invalid, f"{function.__name__}: {name}: {exc}") from exc
    return out


def to_data(value: Any) -> Any:
    """A value as JSON data. Bytes stay bytes: the messages carry them."""

    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: to_data(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        return {str(name): to_data(item) for name, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [to_data(item) for item in value]
    if value is None or isinstance(value, str | int | float | bool | bytes):
        return value
    return str(value) if isinstance(value, Path) else to_jsonable_python(value)


def returned(function: Any, value: Any) -> Any:
    """What ``function`` returned, from the data :func:`to_data` made of it."""

    return read(_hints(function).get("return"), value)


def read(kind: Any, value: Any) -> Any:
    """Data as a value of ``kind``."""

    if kind in (None, type(None), Any):
        return value
    return _adapter(kind).validate_python(value)


__all__ = [
    "BEGIN",
    "PROCESS",
    "PROGRESS",
    "SETTLE",
    "STOPPED",
    "USED",
    "VALUES",
    "arguments_of",
    "method",
    "read",
    "returned",
    "session_values",
    "to_data",
]
