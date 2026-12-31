"""What CLIO keeps of a tool call, and the size of a conversation's context."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from clio.hooks.words import CallOrigin, CallStatus


class ArtifactEdge(StrEnum):
    """How a call and an artifact belong together."""

    #: The call read it.
    used = "used"
    #: The call made it.
    generated = "generated"
    #: The script the call ran.
    script = "script"


@dataclass(frozen=True)
class ArtifactUse:
    """One artifact version a call read or made."""

    edge: ArtifactEdge
    sha256: str = ""
    artifact: str = ""
    version: int = 0
    path: str = ""
    #: The command line, for the script a call ran.
    command: str = ""


@dataclass(frozen=True)
class CallRecord:
    """One tool call, as CLIO recorded it.

    Attributes:
        ref: ``call:<conversation>/<id>``, the reference the agent and a record cite.
        tool: The full name of the tool.
        arguments: The arguments it ran with, after every change.
        original: The arguments as they were first written. The same as ``arguments`` when
            nothing changed them.
        result: Its structured result, else its text. ``None`` while it runs.
        status: What became of it.
        truncated: ``result`` is a part of a larger result. ``host.calls.field`` reads the
            whole one.
        sha256: The digest of the whole result.
        read_only: The tool said it changes nothing.
        bookkeeping: The tool said it only keeps records, asks the person or waits, so the
            call is not work of its own.
        task: The task that goes on with the call after it returned, if any.
        conversation: The conversation that made it.
        origin: Where the call came from.
        parent: The reference of the call whose script made this one; empty for any other.
        agent: The agent that made it.
        model: The model that agent ran on, as ``provider/model``.
        changed_by: The plugins and behaviors that changed or answered it, in order.
        started_at: When it started, as ISO 8601 text.
        completed_at: When it ended; empty while it runs.
        artifacts: The artifact versions it read and made.
        environment: Where it ran, as far as CLIO recorded it: ``tier`` (``host``, ``venv``,
            ``image``...), ``python_version``, ``clio_version``, ``image_digest``.
    """

    ref: str
    tool: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    original: Mapping[str, Any] = field(default_factory=dict)
    result: Any = None
    status: CallStatus = CallStatus.completed
    truncated: bool = False
    sha256: str = ""
    read_only: bool = False
    bookkeeping: bool = False
    task: str = ""
    conversation: str = ""
    origin: CallOrigin = CallOrigin.agent
    parent: str = ""
    agent: str = ""
    model: str = ""
    changed_by: tuple[str, ...] = ()
    started_at: str = ""
    completed_at: str = ""
    artifacts: tuple[ArtifactUse, ...] = ()
    environment: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ContextSize:
    """How full the model's context is, in tokens."""

    tokens: int = 0
    #: The most the model takes; 0 when CLIO does not know it.
    limit: int = 0

    @property
    def share(self) -> float:
        """How much of the limit is used, from 0 to 1; 0 when the limit is not known."""

        return self.tokens / self.limit if self.limit else 0.0


__all__ = ["ArtifactEdge", "ArtifactUse", "CallRecord", "ContextSize"]
