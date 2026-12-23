"""``client.messages``: read a conversation page by page, search it, and queue messages.

:class:`Messages` is :class:`~clio_agent.client.client.MessagesAPI` (post, list, get) with
paging, search, removal and the queue. A queued message waits for the conversation to be
idle; the app shows the same queue above its message box.
"""

from __future__ import annotations

import builtins
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import Field

from clio_agent.client.api._base import Row, given, segment
from clio_agent.client.client import MessagesAPI
from clio_agent.client.types import Message, ModelRef, Part, PostMessageAck


class MessagePage(Row):
    """Some messages of a conversation, the newest first."""

    messages: list[Message] = Field(default_factory=list)
    #: Give it back as ``before`` for the older ones; ``None`` when there are none.
    next_cursor: str | None = None


class MessageMatch(Row):
    """A place in a conversation that holds the text searched for."""

    message_id: str
    part_id: str = ""
    snippet: str = ""
    score: float = 0.0


class QueuedMessage(Row):
    """A message waiting for its turn."""

    id: str
    session_id: str = ""
    #: Changes with every edit; the server refuses a change made from an older one.
    revision: int = 0
    position: int = 0
    created_at: str = ""
    parts: list[Part] = Field(default_factory=list)
    model: ModelRef = Field(default_factory=ModelRef)
    #: Why the server could not send it when its turn came, else ``None``.
    promotion_error: Any = None

    @property
    def text(self) -> str:
        """The text of the message."""

        return "\n".join(part.text for part in self.parts if part.type == "text")


class Messages(MessagesAPI):
    """The messages of a conversation."""

    def page(
        self,
        session_id: str,
        *,
        limit: int = 50,
        before: str | None = None,
        include_system: bool = True,
    ) -> MessagePage:
        """The newest ``limit`` messages, or the newest older than ``before``."""

        params: dict[str, Any] = given(limit=limit, before=before)
        if not include_system:
            params["include_system"] = "false"
        path = f"/v1/sessions/{segment(session_id)}/messages"
        return MessagePage.model_validate(self._client._request("GET", path, params=params).json())

    def search(self, session_id: str, text: str) -> list[MessageMatch]:
        """Where ``text`` appears in the conversation, in any case, the newest first."""

        path = f"/v1/sessions/{segment(session_id)}/messages/search"
        body = self._client._request("GET", path, params={"q": text}).json()
        return [MessageMatch.model_validate(row) for row in body.get("matches") or []]

    def delete(self, session_id: str, message_id: str) -> None:
        """Remove one message from the conversation."""

        self._client._request(
            "DELETE", f"/v1/sessions/{segment(session_id)}/messages/{segment(message_id)}"
        )

    # -- the queue ------------------------------------------------------- #

    def queued(self, session_id: str) -> builtins.list[QueuedMessage]:
        """The waiting messages, in the order they will be sent."""

        body = self._client._request("GET", _queue(session_id)).json()
        return _rows(body)

    def queue(
        self,
        session_id: str,
        text: str,
        *,
        model: str | None = None,
        idempotency_key: str | None = None,
        fields: Mapping[str, Any] | None = None,
    ) -> QueuedMessage:
        """Add a message to the end of the queue.

        It is sent when the turn under way ends, and at once when the conversation is
        idle.
        """

        body: dict[str, Any] = {"parts": [{"type": "text", "text": text}]}
        if model:
            account, _, model_id = model.partition("/")
            body["model"] = {"provider_id": account, "model_id": model_id}
        body.update(given(idempotency_key=idempotency_key))
        body.update(fields or {})
        response = self._client._request("POST", _queue(session_id), json=body)
        return QueuedMessage.model_validate(response.json())

    def reorder(
        self, session_id: str, order: Sequence[str | QueuedMessage]
    ) -> builtins.list[QueuedMessage]:
        """Put the queue in this order. Messages not named keep their order, after these.

        Raises:
            ConflictError: The queue changed at the same moment; read it again.
            ValueError: An id is not in the queue.
        """

        waiting = {row.id: row for row in self.queued(session_id)}
        named = [row if isinstance(row, str) else row.id for row in order]
        unknown = [identity for identity in named if identity not in waiting]
        if unknown:
            raise ValueError(f"not in the queue of {session_id}: {', '.join(unknown)}")
        rest = [identity for identity in waiting if identity not in named]
        items = [
            {"id": identity, "revision": waiting[identity].revision} for identity in [*named, *rest]
        ]
        response = self._client._request(
            "POST", f"{_queue(session_id)}/reorder", json={"items": items}
        )
        return _rows(response.json())

    def send_now(self, session_id: str, message: str | QueuedMessage) -> PostMessageAck:
        """Send a queued message now: to the running turn, or as a new one."""

        row = self._waiting(session_id, message)
        path = f"{_queue(session_id)}/{segment(row.id)}/promote"
        body = self._client._request("POST", path, json={"revision": row.revision}).json()
        return PostMessageAck.model_validate(body["acceptance"])

    def unqueue(self, session_id: str, message: str | QueuedMessage) -> None:
        """Take a message out of the queue."""

        row = self._waiting(session_id, message)
        self._client._request(
            "DELETE", f"{_queue(session_id)}/{segment(row.id)}", params={"revision": row.revision}
        )

    def _waiting(self, session_id: str, message: str | QueuedMessage) -> QueuedMessage:
        if isinstance(message, QueuedMessage):
            return message
        found = next((row for row in self.queued(session_id) if row.id == message), None)
        if found is None:
            raise ValueError(f"not in the queue of {session_id}: {message}")
        return found


def _queue(session_id: str) -> str:
    return f"/v1/sessions/{segment(session_id)}/queued-messages"


def _rows(body: Mapping[str, Any]) -> list[QueuedMessage]:
    return [QueuedMessage.model_validate(row) for row in body.get("queued_messages") or []]


__all__ = ["MessageMatch", "MessagePage", "Messages", "QueuedMessage"]
