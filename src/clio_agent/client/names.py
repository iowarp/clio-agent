"""The fixed words of the run surface, as names.

A word with a fixed set of values is written as a name (``Status.completed``,
``Access.working_copy``), not as text, so an editor completes it and a type checker
catches a wrong one before the script runs. Each is a :class:`~enum.StrEnum`: its value is
the word the server reads, and it compares equal to that word.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class Status(StrEnum):
    """How a run ended."""

    completed = "completed"
    input_required = "input_required"
    auth_required = "auth_required"
    failed = "failed"
    cancelled = "cancelled"


class ChangeKind(StrEnum):
    """What happened to a file."""

    created = "created"
    modified = "modified"
    deleted = "deleted"

    @classmethod
    def _missing_(cls, value: object) -> ChangeKind:
        # A newer server may know a kind this client does not: it is kept as it came.
        member = str.__new__(cls, str(value))
        member._name_ = str(value)
        member._value_ = str(value)
        return member


class Access(StrEnum):
    """What an agent may do with an attached data source."""

    read_only = "read_only"
    #: Edits stay in a copy.
    working_copy = "working_copy"
    write_enabled = "write_enabled"


class Action(StrEnum):
    """What a permission rule does with a call it matches."""

    allow = "allow"
    ask = "ask"
    deny = "deny"


def named[Name: StrEnum](setting: str, value: Any, names: type[Name]) -> Name:
    """``value``, which must be one of ``names`` written as a name.

    Raises:
        TypeError: It is text or anything else. The message says what to write.
    """

    if isinstance(value, names):
        return value
    listed = ", ".join(f"{names.__name__}.{member.name}" for member in names)
    if isinstance(value, str) and value in names._value2member_map_:
        wanted = names(value)
        raise TypeError(
            f"{setting} takes a name, not text: write {names.__name__}.{wanted.name} "
            f"in place of {value!r} (from clio import {names.__name__})"
        )
    raise TypeError(f"{setting} takes one of {listed}; got {value!r}")


__all__ = ["Access", "Action", "ChangeKind", "Status", "named"]
