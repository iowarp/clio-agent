"""What the server and a plugin's process say to each other: one JSON object a line.

The process first sends a :class:`Result` with the id :data:`READY`. The server sends
:class:`Call`, and while one runs the plugin's code may send :class:`HostCall` for
``host.<capability>.<method>``. Either side sends :class:`Cancel` for what it asked and no longer
waits for, and answers with :class:`Result` or :class:`Error` under the id of what it answers.
Ids are made by the side that asks, so a server's ``1`` and a process's ``1`` are two things.

Only the standard library, pydantic and ``clio`` are needed here: the plugin's process loads
this module too.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter, ValidationError
from pydantic_core import PydanticSerializationError, to_jsonable_python

from clio.host import Capability
from clio_agent.hooks._events import WireError

#: The id under which the process says that it can take calls.
READY = "ready"
#: The longest message in bytes: an answer of 64 MB, with its bytes as base64.
MAX_LINE = 128 * 1024 * 1024


class TooLargeError(Exception):
    """What a plugin's code gave back is over :data:`MAX_LINE`."""


class PartKind(StrEnum):
    """What a call runs."""

    #: ``arguments`` is ``{"event": ...}``; the result is a list of actions.
    hook = "hook"
    tool = "tool"
    #: ``arguments`` is ``{"args": "<what was typed>"}``.
    command = "command"
    #: A page's data function; ``arguments`` is ``{"request": ...}``.
    data = "data"
    #: No part: what a tool takes. The result is ``{"schema": ..., "timeout": ...}``.
    schema = "schema"


class ErrorReason(StrEnum):
    """Why something failed."""

    #: A ``PermissionError``: for a hook, a refusal with this message.
    denied = "denied"
    raised = "raised"
    cancelled = "cancelled"
    #: The other side does not have the part, the capability or the method.
    unknown = "unknown"
    #: What came back is not data.
    not_data = "not_data"
    #: What came back is larger than a message may be.
    too_large = "too_large"
    #: A ``HostError``; ``code`` is its reason.
    host = "host"


@dataclass(frozen=True)
class Call:
    """Run a part of the plugin.

    ``conversation``, ``turn`` and ``call`` (the reference of the tool call) say on whose
    behalf, for ``host.session`` and for what is recorded.
    """

    id: str
    part: PartKind
    #: The part's own name: a hook's id, a tool's name.
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    #: The file that has it, from the folder the plugin's Python is in, and its name there.
    module: str = ""
    attr: str = ""
    conversation: str = ""
    turn: str = ""
    call: str = ""
    type: Literal["call"] = "call"


@dataclass(frozen=True)
class Cancel:
    """Stop what was asked under this id. A cancelled :class:`Call` is still answered, with
    ``cancelled``; a cancelled :class:`HostCall` is not."""

    id: str
    type: Literal["cancel"] = "cancel"


@dataclass(frozen=True)
class HostCall:
    """The plugin's code used ``host.<capability>.<method>`` while ``during`` runs."""

    id: str
    during: str
    capability: Capability
    method: str
    arguments: dict[str, Any] = field(default_factory=dict)
    type: Literal["host_call"] = "host_call"


@dataclass(frozen=True)
class Result:
    """What a call, or a call to the host, gave back."""

    id: str
    value: Any = None
    type: Literal["result"] = "result"


@dataclass(frozen=True)
class Error:
    """A call, or a call to the host, failed."""

    id: str
    reason: ErrorReason
    message: str = ""
    #: The class of the exception, or the reason of a ``HostError``.
    code: str = ""
    #: Where in the plugin's code, for its author.
    trace: str = ""
    type: Literal["error"] = "error"


type WorkerMessage = Call | Cancel | HostCall | Result | Error

_MESSAGE: TypeAdapter[WorkerMessage] = TypeAdapter(
    Annotated[Call | Cancel | HostCall | Result | Error, Field(discriminator="type")]
)
_BYTES = "$bytes"


def encode(message: WorkerMessage) -> str:
    """``message`` as one line, without the line end. Bytes travel as base64.

    Raises:
        WireError: Something in it is not data, such as an open file.
    """

    try:
        return json.dumps(
            {name: getattr(message, name) for name in message.__dataclass_fields__},
            default=_data,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise WireError(f"this cannot be sent as data: {exc}") from exc


def decode(line: str | bytes) -> WorkerMessage:
    """The message on ``line``.

    Raises:
        WireError: It is none.
    """

    try:
        return _MESSAGE.validate_python(json.loads(line, object_hook=_bytes))
    except (ValueError, ValidationError) as exc:
        raise WireError(f"this is not a message between CLIO and a plugin: {exc}") from exc


def _data(value: Any) -> Any:
    if isinstance(value, bytes | bytearray | memoryview):
        return {_BYTES: base64.b64encode(bytes(value)).decode("ascii")}
    try:
        return to_jsonable_python(value)
    except PydanticSerializationError as exc:
        raise TypeError(str(exc)) from exc


def _bytes(row: dict[str, Any]) -> Any:
    if row.keys() == {_BYTES}:
        return base64.b64decode(row[_BYTES], validate=True)
    return row


__all__ = [
    "MAX_LINE",
    "READY",
    "Call",
    "Cancel",
    "Error",
    "ErrorReason",
    "HostCall",
    "PartKind",
    "Result",
    "TooLargeError",
    "WorkerMessage",
    "decode",
    "encode",
]
