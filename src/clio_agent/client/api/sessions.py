"""``client.sessions``: find conversations, move them, and carry them between servers.

:class:`Sessions` is :class:`~clio_agent.client.client.SessionsAPI` (create, get, update,
fork, events, records) with the parts a script that manages a server needs.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import Field

from clio_agent.client.api._base import LONG_REQUEST_S, Row, given, segment
from clio_agent.client.client import SessionsAPI
from clio_agent.client.types import Session

logger = logging.getLogger("clio_agent.client")

SessionKind = Literal["conversation", "branch", "agent", "lookup", "page"]


class SessionPage(Row):
    """One page of conversations, the most recently used first."""

    sessions: list[Session] = Field(default_factory=list)
    #: Give it back as ``cursor`` for the next page; ``None`` on the last one.
    next_cursor: str | None = None
    #: How many conversations match, on all pages.
    total: int | None = None


class Share(Row):
    """A read-only copy of a conversation, readable with its token."""

    token: str
    session_id: str = ""
    #: The path that serves it on this server.
    url: str = ""
    #: When it stops working, in seconds since 1970; empty when it does not expire.
    expires_at: float | str = ""


class Sessions(SessionsAPI):
    """Every conversation of the server."""

    def list(
        self,
        *,
        search: str | None = None,
        workspace_id: str | None = None,
        include_all_workspaces: bool | None = None,
        archived: bool | None = None,
        parent: str | None = None,
        kinds: Sequence[SessionKind] | None = None,
        family_of: str | None = None,
        waiting_on_person: bool = False,
    ) -> list[Session]:
        """Every conversation that matches, the newest first.

        Args:
            search: Part of a title, in any case.
            workspace_id: One workspace. Without it, and without
                ``include_all_workspaces``, the default workspace's.
            include_all_workspaces: Conversations of every workspace.
            archived: The archived ones instead of the active ones.
            parent: The direct children of this conversation.
            kinds: ``conversation``, ``branch``, ``agent`` (a subagent's), ``lookup`` or
                ``page``.
            family_of: The whole tree this conversation is part of, in any workspace.
            waiting_on_person: Those waiting for an answer or a permission, in any
                workspace, and the conversations they belong to.
        """

        params = _filters(
            search=search,
            workspace_id=workspace_id,
            include_all_workspaces=include_all_workspaces,
            archived=archived,
            parent=parent,
            kinds=kinds,
        )
        params.update(given(family_of=family_of))
        if waiting_on_person:
            params["waiting_on_person"] = "true"
        body = self._client._request("GET", "/v1/sessions", params=params or None).json()
        return [Session.model_validate(row) for row in body.get("sessions") or []]

    def page(
        self,
        *,
        limit: int = 50,
        cursor: str | None = None,
        search: str | None = None,
        workspace_id: str | None = None,
        include_all_workspaces: bool | None = None,
        archived: bool | None = None,
        parent: str | None = None,
        kinds: Sequence[SessionKind] | None = None,
    ) -> SessionPage:
        """One page of what :meth:`list` returns, the most recently used first."""

        params = _filters(
            search=search,
            workspace_id=workspace_id,
            include_all_workspaces=include_all_workspaces,
            archived=archived,
            parent=parent,
            kinds=kinds,
        )
        params.update(given(limit=limit, cursor=cursor))
        response = self._client._request("GET", "/v1/sessions", params=params)
        return SessionPage.model_validate(response.json())

    def delete(self, session_id: str) -> None:
        """Delete a conversation, and the subagents' it owns, with their messages.

        Work under way in it is stopped first, which can take a while.

        Raises:
            ConflictError: The work did not stop (``session_has_active_work``).
        """

        path = f"/v1/sessions/{segment(session_id)}"
        self._client._request("DELETE", path, timeout=LONG_REQUEST_S)

    def move(self, session_id: str, workspace_id: str) -> Session:
        """Move a conversation, and the subagents' it owns, to another workspace.

        Raises:
            ConflictError: Work is running in it (``session_has_active_work``), or it is
                a subagent's, which moves with its conversation (``move_not_allowed``).
        """

        response = self._client._request(
            "POST", f"/v1/sessions/{segment(session_id)}/move", json={"workspace_id": workspace_id}
        )
        return Session.model_validate(response.json())

    def transcript(self, session_id: str) -> dict[str, Any]:
        """The conversation as data: its messages, tool records and events.

        :meth:`export` gives the same as a file to read; :meth:`import_transcript` makes
        a conversation of this one, on this server or another.
        """

        response = self._client._request("GET", f"/v1/sessions/{segment(session_id)}/export")
        return dict(response.json())

    def import_transcript(
        self, transcript: Mapping[str, Any], *, workspace_id: str | None = None
    ) -> Session:
        """Make a new conversation from what :meth:`transcript` returned.

        Its messages come back as finished ones. Files it made are not part of it.

        Args:
            transcript: The conversation as data.
            workspace_id: Where it goes. Without it: the workspace it was in, when this
                server has it, else the default one.

        Raises:
            NotFoundError: There is no workspace ``workspace_id``.
        """

        body = dict(transcript)
        if workspace_id is not None:
            # The server uses its default workspace for one it does not know.
            self._client._request("GET", f"/v1/workspaces/{segment(workspace_id)}")
            body["workspace"] = {"id": workspace_id}
        made = Session.model_validate(
            self._client._request("POST", "/v1/sessions/import", json=body).json()
        )
        sent = len(body.get("messages") or [])
        if made.message_count < sent:
            logger.warning(
                "import_transcript: the server could not read %d of %d messages; "
                "conversation %s is without them",
                sent - made.message_count,
                sent,
                made.id,
            )
        return made

    def share(self, session_id: str, *, expires_in: float | None = None) -> Share:
        """Make a read-only link to the conversation as it is when it is opened.

        ``expires_in`` is in seconds; without it the link works until the server stops.
        """

        if expires_in is not None and expires_in < 1:
            raise ValueError("expires_in is in seconds, at least 1")
        body = {} if expires_in is None else {"ttl_s": int(expires_in)}
        response = self._client._request(
            "POST", f"/v1/sessions/{segment(session_id)}/share", json=body
        )
        return Share.model_validate(response.json())

    def shared(self, token: str) -> dict[str, Any]:
        """What a :class:`Share` token opens: the session and its messages."""

        return dict(self._client._request("GET", f"/v1/shared/{segment(token)}").json())


def _filters(
    *,
    search: str | None,
    workspace_id: str | None,
    include_all_workspaces: bool | None,
    archived: bool | None,
    parent: str | None,
    kinds: Sequence[SessionKind] | None,
) -> dict[str, Any]:
    params: dict[str, Any] = given(q=search, workspace_id=workspace_id, parent_session_id=parent)
    if kinds:
        params["kinds"] = ",".join([kinds] if isinstance(kinds, str) else kinds)
    for name, value in (
        ("include_all_workspaces", include_all_workspaces),
        ("archived", archived),
    ):
        if value is not None:
            params[name] = "true" if value else "false"
    return params


__all__ = ["SessionKind", "SessionPage", "Sessions", "Share"]
