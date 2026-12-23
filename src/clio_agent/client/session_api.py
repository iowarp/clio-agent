"""The control and record routes of a session, as :class:`SessionsAPI` offers them.

Split from :mod:`clio_agent.client.client`, which keeps the session's lifecycle: here are
stop, rewind, retry, export and compaction, and the records a run leaves (diffs, tasks,
artifacts, trace, provenance, context frames). Rows come back as the server sends them;
:mod:`clio_agent.client.results` gives a run's records their types.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient

#: What a stop does to the work the session started.
StopChildren = Literal["stop", "keep"]
#: What an exported archive holds.
ExportMode = Literal["transcript", "effects", "full"]

#: Compaction asks a model for a summary, and an export packs files: both outlast the
#: client's ordinary request timeout.
LONG_REQUEST_S = 600.0
_PAGE = 200


class SessionRecordsAPI:
    """Control and read routes under ``/v1/sessions/{sid}`` (mixed into ``SessionsAPI``)."""

    _client: ClioClient

    # -- control -------------------------------------------------------- #

    def cancel(self, session_id: str, *, children: StopChildren = "stop") -> None:
        """POST /v1/sessions/{sid}/cancel — stop the running turn.

        ``children="stop"`` also stops the subagents and background work it started;
        ``"keep"`` leaves them running. Stopping an idle session is not an error.
        """

        self._client._request(
            "POST", f"/v1/sessions/{session_id}/cancel", json={"children": children}
        )

    def rewind(
        self, session_id: str, message_id: str, *, include_target: bool = False
    ) -> dict[str, Any]:
        """POST /v1/sessions/{sid}/rewind — drop every message after ``message_id`` (and
        that message too with ``include_target``)."""

        body = {"message_id": message_id, "include_target": include_target}
        return dict(
            self._client._request("POST", f"/v1/sessions/{session_id}/rewind", json=body).json()
        )

    def retry(
        self,
        session_id: str,
        message_id: str,
        *,
        notes: str = "",
        timeout_s: float | None = None,
        traceparent: str = "",
    ) -> dict[str, Any]:
        """POST /v1/sessions/{sid}/messages/{mid}/retry — run the turn of a message again.

        Returns the attempt; ``metadata.queued_user_message_id`` is the new turn, and
        ``metadata.execution_blocked_reason`` says why none was started. ``timeout_s`` and
        ``traceparent`` are a message's (:meth:`MessagesAPI.post`).
        """

        path = f"/v1/sessions/{session_id}/messages/{message_id}/retry"
        body: dict[str, Any] = {"execute": True, "notes": notes}
        if timeout_s is not None:
            body["timeout_s"] = timeout_s
        if traceparent:
            body["traceparent"] = traceparent
        return dict(self._client._request("POST", path, json=body).json())

    def compact(self, session_id: str, *, focus: str = "") -> dict[str, Any]:
        """POST /v1/sessions/{sid}/compact — summarize the conversation so far, now."""

        path = f"/v1/sessions/{session_id}/compact"
        body = {"focus": focus} if focus else {}
        return dict(self._client._request("POST", path, json=body, timeout=LONG_REQUEST_S).json())

    def export(self, session_id: str, mode: ExportMode = "full") -> bytes:
        """GET /v1/sessions/{sid}/export — the session as a file: an HTML page for
        ``transcript``, a ZIP for ``effects`` (with the files it made) and ``full``."""

        path = f"/v1/sessions/{session_id}/export"
        return self._client._request(
            "GET", path, params={"mode": mode}, timeout=LONG_REQUEST_S
        ).content

    def set_context_preferences(
        self,
        session_id: str,
        *,
        auto_compact: bool | None = None,
        compact_at: float | None = None,
    ) -> dict[str, Any]:
        """PATCH /v1/sessions/{sid}/context/preferences — when the session compacts."""

        given = {"automatic_compaction": auto_compact, "autocompact_pct": compact_at}
        body = {key: value for key, value in given.items() if value is not None}
        path = f"/v1/sessions/{session_id}/context/preferences"
        return dict(self._client._request("PATCH", path, json=body).json())

    # -- records -------------------------------------------------------- #

    def artifacts(self, session_id: str, *, include_children: bool = True) -> list[dict[str, Any]]:
        """GET /v1/sessions/{sid}/artifacts — every artifact record, newest first."""

        params: dict[str, Any] = {
            "limit": _PAGE,
            "include_children": "true" if include_children else "false",
        }
        path = f"/v1/sessions/{session_id}/artifacts"
        return list(self._pages(path, "artifacts", params, answer="next_cursor", ask="before"))

    def tasks(self, session_id: str) -> list[dict[str, Any]]:
        """GET /v1/sessions/{sid}/tasks/query — every task of the session's tree, oldest
        first (the session's own turns included)."""

        path = f"/v1/sessions/{session_id}/tasks/query"
        return list(self._pages(path, "tasks", {"limit": _PAGE}, answer="cursor", ask="cursor"))

    def task_result(self, session_id: str, handle: str) -> dict[str, Any]:
        """GET /v1/sessions/{sid}/tasks/{handle}/result."""

        path = f"/v1/sessions/{session_id}/tasks/{handle}/result"
        return dict(self._client._request("GET", path).json())

    def diffs(self, session_id: str) -> list[dict[str, Any]]:
        """GET /v1/sessions/{sid}/diffs — the files this one session's agent changed."""

        body = self._client._request("GET", f"/v1/sessions/{session_id}/diffs").json()
        return list(body.get("diffs") or [])

    def changes(self, session_id: str) -> list[dict[str, Any]]:
        """GET /v1/sessions/{sid}/diffs — every recorded change of this one session's
        files, oldest first: what commands wrote and deletions included."""

        body = self._client._request("GET", f"/v1/sessions/{session_id}/diffs").json()
        return list(body.get("changes") or [])

    def revert_diff(self, session_id: str, change_id: str) -> dict[str, Any]:
        """POST /v1/sessions/{sid}/diffs/revert — undo one change; returns its row."""

        path = f"/v1/sessions/{session_id}/diffs/revert"
        body = self._client._request("POST", path, json={"id": change_id}).json()
        return dict(body.get("reverted") or {})

    def trace(self, session_id: str, *, scope: str = "", limit: int = 500) -> list[dict[str, Any]]:
        """GET /v1/sessions/{sid}/trace — the newest ``limit`` events (at most 2000),
        oldest first; ``scope`` keeps one namespace, such as ``"tool."``."""

        params = {"scope": scope, "limit": limit}
        body = self._client._request("GET", f"/v1/sessions/{session_id}/trace", params=params)
        return list(body.json().get("events") or [])

    def provenance(self, session_id: str) -> dict[str, Any]:
        """GET /v1/sessions/{sid}/provenance/execution — what ran, on what, with what."""

        path = f"/v1/sessions/{session_id}/provenance/execution"
        return dict(self._client._request("GET", path).json())

    def context_frames(self, session_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        """GET /v1/sessions/{sid}/context/frames — what the model was given each turn (the
        newest ``limit``, at most 200)."""

        path = f"/v1/sessions/{session_id}/context/frames"
        body = self._client._request("GET", path, params={"limit": limit}).json()
        return list(body.get("frames") or [])

    def _pages(
        self, path: str, key: str, params: dict[str, Any], *, answer: str, ask: str
    ) -> Iterator[dict[str, Any]]:
        """Every row of a paged listing whose next cursor is ``answer`` and is sent as ``ask``."""

        cursor: str | None = None
        while True:
            query = {**params, ask: cursor} if cursor else params
            body = self._client._request("GET", path, params=query).json()
            yield from body.get(key) or []
            following = body.get(answer)
            if not following or following == cursor:
                return
            cursor = str(following)


__all__ = ["ExportMode", "SessionRecordsAPI", "StopChildren"]
