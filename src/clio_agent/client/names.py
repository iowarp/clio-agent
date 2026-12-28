"""The fixed words of the run surface, as names.

A word with a fixed set of values is written as a name (``Status.completed``,
``Access.working_copy``), not as text, so an editor completes it and a type checker
catches a wrong one before the script runs. Each is a :class:`~enum.StrEnum`: its value is
the word the server reads, and it compares equal to that word.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ServerWord(StrEnum):
    """A name for a word the server sends. One this client does not know is kept as it came."""

    @classmethod
    def _missing_(cls, value: object) -> ServerWord:
        member = str.__new__(cls, str(value))
        member._name_ = str(value)
        member._value_ = str(value)
        return member


class Status(ServerWord):
    """How a run ended."""

    completed = "completed"
    input_required = "input_required"
    auth_required = "auth_required"
    failed = "failed"
    cancelled = "cancelled"


class ChangeKind(ServerWord):
    """What happened to a file."""

    created = "created"
    modified = "modified"
    deleted = "deleted"
    #: Only the report of a coding peer has it.
    renamed = "renamed"


class TaskKind(ServerWord):
    """What a task is."""

    shell = "Shell"
    download = "Download"
    indexing = "Indexing"
    code = "Code"
    mcp = "MCP"
    #: A conversation's own turn.
    session = "Session"
    subagent = "Subagent"
    question = "Question"


class TaskStatus(ServerWord):
    """How far a task is, or how it ended."""

    accepted = "accepted"
    queued = "queued"
    running = "running"
    working = "working"
    active = "active"
    input_required = "input_required"
    paused = "paused"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"
    interrupted = "interrupted"
    task_state_uncertain = "task_state_uncertain"
    unknown = "unknown"


class TaskOrder(StrEnum):
    """The order ``client.tasks.query`` gives tasks in."""

    #: The first created first.
    oldest = "oldest"
    #: The latest created first.
    newest = "newest"
    #: Only tasks that have ended, the latest ended first.
    finished = "finished"


class InputKind(StrEnum):
    """What an ``AskedInput`` asks for: a tool's form, a page to open, a connector's set-up."""

    form = "form"
    url = "url"
    connector = "connector"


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


__all__ = [
    "Access",
    "Action",
    "ChangeKind",
    "InputKind",
    "ServerWord",
    "Status",
    "TaskKind",
    "TaskOrder",
    "TaskStatus",
    "named",
]
