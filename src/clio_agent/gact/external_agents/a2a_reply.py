"""What an A2A agent answers, as the text of one reply.

An agent answers with a message, or with a task whose status messages and artifacts arrive
in pieces and may come again whole in a later snapshot of the task. :class:`Reply` puts
them together and says of each event what is new, so that text is shown as it arrives and
never twice.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from a2a.types.a2a_pb2 import Artifact, Message, Part, StreamResponse, Task, TaskState, TaskStatus
from google.protobuf.json_format import MessageToDict

_WORKING = frozenset(
    {
        TaskState.TASK_STATE_UNSPECIFIED,
        TaskState.TASK_STATE_SUBMITTED,
        TaskState.TASK_STATE_WORKING,
    }
)


def state_word(state: int) -> str:
    """A task's state as CLIO writes it, such as ``input-required``."""

    if state not in TaskState.values():
        return "unknown"
    name = TaskState.Name(TaskState.ValueType(state))
    return name.removeprefix("TASK_STATE_").lower().replace("_", "-")


def _part_text(part: Part) -> str:
    """A part of a message or artifact as text. A file is named, as CLIO reads text only."""

    kind = part.WhichOneof("content")
    if kind == "text":
        return part.text
    if kind == "data":
        return json.dumps(MessageToDict(part.data), ensure_ascii=False)
    if kind == "url":
        return f"{part.filename}: {part.url}" if part.filename else part.url
    if kind == "raw":
        what = ", ".join(filter(None, (part.media_type, f"{len(part.raw)} bytes")))
        return f"[file {part.filename or 'without a name'} ({what}) was sent and is not kept]"
    return ""


def _text(parts: Iterable[Part]) -> str:
    return "\n".join(filter(None, map(_part_text, parts)))


def _artifact_text(parts: Iterable[Part]) -> str:
    """An artifact's text. A streamed artifact's pieces are its parts, cut anywhere, so text
    that follows text is one text; anything else stands on a line of its own."""

    text, after_text = "", False
    for part in parts:
        said, is_text = _part_text(part), part.WhichOneof("content") == "text"
        if said:
            text += said if not text or (is_text and after_text) else f"\n{said}"
            after_text = is_text
    return text


class Reply:
    """The text of one turn of an agent, put together from its events."""

    def __init__(self) -> None:
        #: Artifact id -> its text now, in the order they came, and how much was shown.
        self._artifacts: dict[str, str] = {}
        self._shown: dict[str, str] = {}
        self._messages: list[str] = []
        self._seen: set[str] = set()
        self._any = False

    def take(self, event: StreamResponse) -> list[str]:
        """Take in one event, and return the text to show now."""

        payload = event.WhichOneof("payload")
        if payload == "message":
            return self._message(event.message)
        if payload == "artifact_update":
            update = event.artifact_update
            return self._artifact(update.artifact, append=update.append)
        if payload == "status_update":
            return self._status(event.status_update.status)
        if payload == "task":
            return self.snapshot(event.task)
        return []

    def snapshot(self, task: Task) -> list[str]:
        """Take in a whole task: its artifacts replace the pieces that came before."""

        new = [text for artifact in task.artifacts for text in self._artifact(artifact)]
        return [*new, *self._status(task.status)]

    def _show(self, text: str, *, apart: bool) -> list[str]:
        if not text:
            return []
        separator = "\n" if apart and self._any else ""
        self._any = True
        return [separator + text]

    def _message(self, message: Message) -> list[str]:
        text = _text(message.parts)
        if not text or (message.message_id and message.message_id in self._seen):
            return []
        self._seen.add(message.message_id)
        apart = not self._messages
        self._messages.append(text)
        return self._show(text, apart=apart)

    def _status(self, status: TaskStatus) -> list[str]:
        """The message of a status, unless it repeats at the end what was said before."""

        text = _text(status.message.parts)
        said = (self._messages[-1:], ["".join(self._messages)], [self._joined()])
        if status.state not in _WORKING and text and [text] in said:
            return []
        return self._message(status.message)

    def _artifact(self, artifact: Artifact, *, append: bool = False) -> list[str]:
        """A piece is shown as it comes; a first or replacing one waits until it is added to
        or the reply ends, since what was shown cannot be taken back."""

        key, text = artifact.artifact_id, _artifact_text(artifact.parts)
        shown = self._shown.setdefault(key, "")
        self._artifacts[key] = now = self._artifacts.get(key, "") + text if append else text
        if not (append or shown) or not now.startswith(shown) or now == shown:
            return []
        self._shown[key] = now
        return self._show(now[len(shown) :], apart=not shown)

    def finish(self) -> list[str]:
        """The text that waited, once nothing more comes."""

        if self._joined() == "".join(self._messages):
            return []
        waiting = [key for key, text in self._artifacts.items() if text and not self._shown[key]]
        self._shown.update({key: self._artifacts[key] for key in waiting})
        return [text for key in waiting for text in self._show(self._artifacts[key], apart=True)]

    def replaced(self) -> list[str]:
        """Artifacts that took the place of text already shown, once nothing more comes.

        Text cannot be taken back, so each is said again, whole and apart from what it
        replaces, unless what was shown ends with it.
        """

        out = []
        for key, text in self._artifacts.items():
            if text and (shown := self._shown[key]) and not shown.endswith(text):
                self._shown[key] = text
                out.append(text)
        return out

    def _joined(self) -> str:
        return "\n".join(filter(None, self._artifacts.values()))

    @property
    def text(self) -> str:
        """The whole reply: what the agent said, then its artifacts."""

        said, made = "".join(self._messages), self._joined()
        return made if said == made else "\n".join(filter(None, (said, made)))


def identity(event: StreamResponse) -> tuple[str, str] | None:
    """The task and context an event is about, or ``None`` for a message."""

    payload = event.WhichOneof("payload")
    if payload == "task":
        return event.task.id, event.task.context_id
    if payload == "status_update":
        return event.status_update.task_id, event.status_update.context_id
    if payload == "artifact_update":
        return event.artifact_update.task_id, event.artifact_update.context_id
    return None


def state(event: StreamResponse) -> int | None:
    """The state of the task after an event, or ``None`` when it does not say."""

    payload = event.WhichOneof("payload")
    if payload == "task":
        return event.task.status.state
    if payload == "status_update":
        return event.status_update.status.state
    return None


def metadata(event: StreamResponse, key: str) -> Mapping[str, Any]:
    """What an event says for the protocol extension ``key``."""

    payload = event.WhichOneof("payload")
    if payload is None:
        return {}
    said = MessageToDict(getattr(event, payload).metadata).get(key)
    return said if isinstance(said, Mapping) else {}


__all__ = ["Reply", "identity", "metadata", "state", "state_word"]
