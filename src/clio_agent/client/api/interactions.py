"""``client.interactions``: what a conversation's agents are waiting for a person to answer.

Questions, permissions and setup cards, of a conversation and of the subagents it started,
in one list. A script's own runs never wait for a person; this is for conversations that do.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import Field

from clio_agent.client.api._base import Namespace, Row, given, segment


class Interaction(Row):
    """Something a person is asked."""

    id: str
    #: ``question``, ``permission``, ``a2ui``, ...
    kind: str = ""
    title: str = ""
    prompt: str = ""
    #: ``pending`` until it is answered.
    status: str = "pending"
    #: An agent waits for this answer.
    requires_human_response: bool = False
    #: The session that asked.
    owner_session_id: str = ""
    #: What it can be answered with, such as ``allow`` and ``deny``.
    actions: list[str] = Field(default_factory=list)
    #: What it is about: the options of a question, the tool call of a permission.
    payload: dict[str, Any] = Field(default_factory=dict)


class InteractionList(Row):
    """The interactions of a conversation."""

    interactions: list[Interaction] = Field(default_factory=list)
    #: Why some are missing from the list; empty when none is.
    degradations: list[dict[str, str]] = Field(default_factory=list)


class Interactions(Namespace):
    """What waits for a person."""

    def list(
        self, session_id: str, *, include_children: bool = True, resolved: bool = False
    ) -> InteractionList:
        """What a conversation and its subagents ask, the newest first.

        ``resolved`` adds the last ones that were answered.
        """

        path = f"/v1/sessions/{segment(session_id)}/interactions"
        return InteractionList.model_validate(
            self._get(path, include_children=include_children, include_recent_resolved=resolved)
        )

    def respond(
        self,
        session_id: str,
        interaction: str | Interaction,
        *,
        action: str | None = None,
        answer: str | None = None,
        selected: Sequence[str] | None = None,
        values: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> Interaction:
        """Answer one of them.

        Args:
            session_id: The conversation it was listed for.
            interaction: The interaction, or its id.
            action: One of its ``actions``. A question is answered without one.
            answer: The words of the answer; for a permission, a comment the agent reads.
            selected: The values of the options chosen.
            values: What a connector's setup card asks for; it may hold secrets.
            metadata: The fields of a form.

        Raises:
            ConflictError: It was answered already.
            InvalidRequestError: It cannot be answered this way.
        """

        identity = interaction if isinstance(interaction, str) else interaction.id
        body = given(
            action=action,
            answer=answer,
            selected_options=[*selected] if selected else None,
            values=dict(values) if values else None,
            metadata=dict(metadata) if metadata else None,
        )
        path = f"/v1/sessions/{segment(session_id)}/interactions/{segment(identity)}/respond"
        return Interaction.model_validate(self._send("POST", path, body)["interaction"])


__all__ = ["Interaction", "InteractionList", "Interactions"]
