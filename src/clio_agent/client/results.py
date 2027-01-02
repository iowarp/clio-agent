"""What a run returns: :class:`RunResult` and the records it reads from the server.

The outcome (status, text, error, usage) is in the result when it is returned. The lists
that cost a request each (``artifacts``, ``changes``, ``tasks``) are fetched when first
read, so read them while the client is open. Every file is read over the API, so all of
it works against a server on another machine.
"""

from __future__ import annotations

import contextlib
import logging
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from clio_agent.client.api.tasks import cancel_task, pause_task, resume_task
from clio_agent.client.errors import (
    ClioConnectionError,
    ClioSDKError,
    NotFoundError,
    ResultUnavailable,
    RunFailed,
    error_from_response,
)
from clio_agent.client.names import ChangeKind, Status, TaskKind, TaskStatus
from clio_agent.client.types import ErrorInfo, Message

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient

logger = logging.getLogger("clio_agent.client")

#: Task kinds that are an agent working in a session of its own (or this one).
AGENT_KINDS = frozenset({TaskKind.subagent, TaskKind.session})


def moment(stamp: str) -> datetime | None:
    """A server timestamp as an aware ``datetime``; ``None`` when it is not one."""

    try:
        value = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# usage
# --------------------------------------------------------------------------- #


class Usage(dict[str, Any]):
    """Tokens and cost over the run's whole session tree.

    The server's own record (``usage["tokens_input"]``, ``usage.get("cost_usd")``), with
    its fields as attributes. ``usage.cost_usd`` differs from ``usage["cost_usd"]`` in one
    case: it is ``None``, not ``0.0``, when no turn reported a cost (a subscription, a
    local model).
    """

    @property
    def cost_usd(self) -> float | None:
        """What the run cost, or ``None`` when no turn had a known cost."""
        cost = float(self.get("cost_usd") or 0.0)
        unknown = int(self.get("turns_without_cost") or 0)
        return None if not cost and unknown >= self.turns else cost

    @property
    def tokens_input(self) -> int:
        return int(self.get("tokens_input") or 0)

    @property
    def tokens_output(self) -> int:
        return int(self.get("tokens_output") or 0)

    @property
    def tokens_cached(self) -> int:
        """Input tokens the provider read from its cache."""
        return int(self.get("tokens_cached") or 0)

    @property
    def turns(self) -> int:
        return int(self.get("turns") or 0)

    @property
    def sessions(self) -> int:
        """How many sessions the tree has: this one and each subagent's."""
        return int(self.get("sessions") or 0)

    @property
    def by_model(self) -> dict[str, Usage]:
        """The same numbers per model, by ``provider/model``."""
        return {name: Usage(row) for name, row in (self.get("by_model") or {}).items()}


# --------------------------------------------------------------------------- #
# artifacts, changes, tasks, trace
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Artifact:
    """A file the session registered as an artifact, at its latest version.

    ``path`` is where the file is on the server's machine; ``read_bytes()`` and ``save()``
    work wherever the server runs.
    """

    path: str
    artifact_id: str
    version: int
    name: str = ""
    workspace_id: str = ""
    media_type: str = ""
    _client: ClioClient | None = field(default=None, repr=False, compare=False)

    @property
    def _bytes_path(self) -> str:
        return f"/v1/artifacts/{self.artifact_id}/bytes"

    def read_bytes(self) -> bytes:
        """The artifact's bytes, checked by the server against the recorded version."""

        client = _open_client(self._client, f"artifact {self.name}")
        return client._request("GET", self._bytes_path).content

    def save(self, folder_or_path: str | os.PathLike[str]) -> Path:
        """Download the artifact to a folder (under its own name) or to a file path.

        An existing folder, or a path ending in a separator, is a folder. Missing folders
        are made. The file appears only once it is complete. Returns where it is.
        """

        client = _open_client(self._client, f"artifact {self.name}")
        text = os.fspath(folder_or_path)
        target = Path(text)
        if target.is_dir() or text.endswith(("/", os.sep)):
            target = target / self.name.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, partial = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
        try:
            with os.fdopen(handle, "wb") as out:
                self._download(client, out)
            os.replace(partial, target)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(partial)
            raise
        return target

    def _download(self, client: ClioClient, out: Any) -> None:
        try:
            with client._stream("GET", self._bytes_path, headers={}) as response:
                if response.status_code >= 400:
                    response.read()
                    raise error_from_response(response)
                for chunk in response.iter_bytes():
                    out.write(chunk)
        except httpx.TransportError as exc:
            raise ClioConnectionError(f"downloading artifact {self.name} failed: {exc}") from exc


@dataclass
class Change:
    """One change the run's agents made to a file, whichever tool or command made it."""

    id: str
    path: str
    #: What happened to the file.
    kind: ChangeKind
    #: The change as a unified diff; empty for a binary or large file, and for a file
    #: whose content the server did not keep.
    diff: str
    #: The session whose agent made it (a subagent's, or the run's own).
    session_id: str
    lines_added: int = 0
    lines_removed: int = 0
    #: How the server saw it: ``content_hash``, or ``metadata_hash`` (size and
    #: modification time) for a file too large to hash.
    detected_by: str = ""
    #: The tool whose call made it, such as ``fs_edit_file`` or ``shell_bash``.
    tool: str = ""
    #: ``applied``, or ``reverted`` once undone.
    status: str = "applied"
    #: Why the server can not undo it, when it can not.
    undo_unavailable_reason: str = ""
    #: What is worth knowing of the write, each with its ``reason`` and a ``message``:
    #: ``written_in_place``, or ``other_names_unchanged`` for a file with hard links.
    notes: list[dict[str, str]] = field(default_factory=list)
    _client: ClioClient | None = field(default=None, repr=False, compare=False)

    def revert(self) -> None:
        """Undo this change: put back what the file held, or delete a file it created.

        The server refuses, with a typed reason, when the file changed since
        (``file_changed_since_write``) or its earlier content was not kept
        (``undo_unavailable``). Of several changes to one file, undo the last one first.
        """

        client = _open_client(self._client, f"the change to {self.path}")
        row = client.sessions.revert_diff(self.session_id, self.id)
        self.status = str(row.get("status") or "reverted")


@dataclass(frozen=True)
class RunTask:
    """A subagent, or background work such as a shell command, a run started."""

    #: What it is, such as ``TaskKind.subagent``.
    kind: TaskKind
    label: str
    #: How far it is, or how it ended.
    status: TaskStatus
    #: The session it runs in: a subagent's own, or the one that started the work.
    session_id: str
    handle: str
    created_at: str = ""
    #: What an active task is doing, e.g. ``waiting_for_input`` when a peer needs a reply.
    activity: str = ""
    _root: str = field(default="", repr=False, compare=False)
    _client: ClioClient | None = field(default=None, repr=False, compare=False)

    def result(self) -> Any:
        """What the task returned: a subagent's answer as text, else the task's own value.

        Raises:
            ResultUnavailable: The task is still running, or its value is too large for
                the server to return (the message names the file it is kept in).
        """

        client = _open_client(self._client, f"task {self.label}")
        body = client.sessions.task_result(self._root or self.session_id, self.handle)
        if body.get("pending"):
            raise ResultUnavailable(
                f"Task {self.label} ({self.handle}) is still {body.get('status')}: it has no "
                "result yet. Read it again once it has ended."
            )
        value = body.get("result")
        kept = body.get("result_file")
        if value is None and isinstance(kept, dict):
            raise ResultUnavailable(
                f"The result of task {self.label} ({self.handle}) is too large to return "
                f"({kept.get('bytes')} bytes). The server keeps it at {kept.get('path')}."
            )
        if self.kind in AGENT_KINDS and isinstance(value, dict) and "answer" in value:
            return value["answer"]
        return value

    def cancel(self) -> None:
        """Stop the task.

        Raises:
            TaskRefused: The server could not stop it.
        """

        cancel_task(self)

    def pause(self) -> None:
        """Hold a subagent before its next step; commands it started go on."""

        pause_task(self)

    def resume(self) -> None:
        """Let a paused subagent go on."""

        resume_task(self)


@dataclass(frozen=True)
class TraceEvent:
    """One event of a session's trace."""

    type: str
    at: str
    summary: str
    status: str = ""
    session_id: str = ""
    turn_id: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    #: The whole event, as the server recorded it.
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> TraceEvent:
        """The event the server's trace row describes."""

        payload = row.get("payload")
        return cls(
            type=str(row.get("event_type") or ""),
            at=str(row.get("occurred_at") or ""),
            summary=str(row.get("summary") or ""),
            status=str(row.get("status") or ""),
            session_id=str(row.get("session_id") or ""),
            turn_id=str(row.get("turn_id") or ""),
            payload=payload if isinstance(payload, dict) else {},
            raw=row,
        )


def _open_client(client: ClioClient | None, what: str) -> ClioClient:
    """The client to read ``what`` with, refusing clearly once it is closed."""

    if client is None:
        raise ResultUnavailable(f"Cannot read {what}: this record is not from a server.")
    if client._http.is_closed:
        raise ResultUnavailable(
            f"Cannot read {what}: the client is closed. Read it before the client closes "
            "(inside its 'with' block)."
        )
    return client


# --------------------------------------------------------------------------- #
# reading a run's records
# --------------------------------------------------------------------------- #


@dataclass
class RunRecords:
    """Reads the records of one run, which began at ``since`` on the server's clock and
    ends, for this purpose, where the session's next run begins (``until``)."""

    client: ClioClient
    session_id: str
    workspace_root: str = ""
    since: str = ""
    until: str = ""

    def in_run(self, stamp: str) -> bool:
        """Whether something recorded at ``stamp`` belongs to this run."""

        at, since, until = moment(stamp), moment(self.since), moment(self.until)
        if at is None:
            return True
        return (since is None or at >= since) and (until is None or at < until)

    def artifacts(self) -> list[Artifact]:
        """Every artifact the session's tree wrote, newest first."""

        client = _open_client(self.client, "artifacts")
        rows = client.sessions.artifacts(self.session_id)
        return [self._artifact(row) for row in rows if _written_by_run(row)]

    def _artifact(self, row: dict[str, Any]) -> Artifact:
        name = str(row.get("name") or "")
        head_id = str(row.get("head_artifact_id") or "")
        versions = row.get("versions") or [{}]
        head = next((v for v in versions if v.get("artifact_id") == head_id), versions[-1])
        root = self.workspace_root
        # The version records where the file is; the record's name is only its label.
        fallback = os.path.join(root, name) if root and not os.path.isabs(name) else name
        return Artifact(
            path=str(head.get("path") or fallback),
            artifact_id=head_id,
            version=int(row.get("latest_version") or 0),
            name=name,
            workspace_id=str(row.get("workspace_id") or ""),
            media_type=str(head.get("media_type") or ""),
            _client=self.client,
        )

    def tasks(self) -> list[RunTask]:
        """The subagents and background work the run started, oldest first."""

        return [task for task in self._tree_tasks() if self.in_run(task.created_at)]

    def _tree_tasks(self) -> list[RunTask]:
        client = _open_client(self.client, "tasks")
        found = []
        for row in client.sessions.tasks(self.session_id):
            owner = str((row.get("owner") or {}).get("session_id") or "")
            kind = TaskKind(str(row.get("kind") or ""))
            if kind in AGENT_KINDS and owner == self.session_id:
                continue  # the session's own turn, not something it started
            if row.get("raw_status") == "inline":
                continue  # a tool call that answered at once, not background work
            found.append(
                RunTask(
                    kind=kind,
                    label=str(row.get("label") or ""),
                    status=TaskStatus(str(row.get("status") or "")),
                    session_id=owner,
                    handle=str(row.get("handle") or ""),
                    created_at=str(row.get("created_at") or ""),
                    activity=str(row.get("activity") or ""),
                    _root=self.session_id,
                    _client=self.client,
                )
            )
        return found

    def changes(self) -> list[Change]:
        """The file changes of the run's session and of every subagent's, oldest first.

        A row the server could not attribute (a known file changed while none of the
        session's calls ran) is not the run's and is left out.
        """

        client = _open_client(self.client, "changes")
        children = [t.session_id for t in self._tree_tasks() if t.kind in AGENT_KINDS]
        found: list[tuple[str, Change]] = []
        for sid in dict.fromkeys([self.session_id, *filter(None, children)]):
            try:
                rows = client.sessions.changes(sid)
            except NotFoundError:
                if sid == self.session_id:
                    raise
                logger.warning("changes of session %s left out: it was deleted", sid)
                continue
            for row in rows:
                at = str(row.get("recorded_at") or "")
                if row.get("made_by") == "agent" and self.in_run(at):
                    found.append((at, _change(row, sid, self.client)))
        return [change for _at, change in sorted(found, key=lambda pair: pair[0])]


def _change(row: dict[str, Any], session_id: str, client: ClioClient) -> Change:
    return Change(
        id=str(row.get("id") or ""),
        path=str(row.get("path") or ""),
        kind=ChangeKind(str(row.get("kind") or "")),
        diff=str(row.get("unified_diff") or ""),
        session_id=session_id,
        lines_added=int(row.get("lines_added") or 0),
        lines_removed=int(row.get("lines_removed") or 0),
        detected_by=str(row.get("detected_by") or ""),
        notes=list(row.get("notes") or []),
        tool=str(row.get("tool_name") or ""),
        status=str(row.get("status") or "applied"),
        undo_unavailable_reason=str(row.get("undo_unavailable_reason") or ""),
        _client=client,
    )


def _written_by_run(row: dict[str, Any]) -> bool:
    """Whether one of the run's sessions wrote a version of this record.

    The listing also carries records the run only used (a file it read becomes a
    ``used-script`` / ``used-granted-file`` version); those are not its artifacts.
    """

    sessions = set(row.get("producing_session_ids") or [])
    for version in row.get("versions") or []:
        producer = version.get("producer") or {}
        written = not str(producer.get("designation") or "").startswith("used-")
        if written and (not sessions or producer.get("session_id") in sessions):
            return True
    return False


# --------------------------------------------------------------------------- #
# the result
# --------------------------------------------------------------------------- #

#: What the server names the output a text part holds (``answer``; ``next_thought`` for
#: what an agent says before a tool call).
_OUTPUT_FIELD = "signature_field_name"


def final_answer(message: Message) -> str:
    """The answer among what ``message`` says.

    The server marks the text that is the turn's answer, and a hook's revision of it
    (``revises``). A message with neither mark (an older server's, a run that ended before
    it answered) is read by its order: the text after its last tool call.
    """

    texts = [part for part in message.parts if part.type == "text" and part.text]
    revised = [part for part in texts if part.metadata.get("revises")]
    marked = [part for part in texts if part.metadata.get(_OUTPUT_FIELD) == "answer"]
    if revised or marked:
        return (revised or marked)[-1].text
    calls = [at for at, part in enumerate(message.parts) if part.type.startswith("tool_")]
    after = message.parts[calls[-1] + 1 :] if calls else message.parts
    return "\n".join(part.text for part in after if part.type == "text" and part.text)


class OutputUnavailable(ClioSDKError):
    """``result.output`` was read on a run that produced none.

    Attributes:
        result: The run's :class:`RunResult`.
        error: Why the run failed; ``None`` when it did not, and no type was asked for.
    """

    def __init__(self, result: RunResult) -> None:
        self.result = result
        self.error = result.error
        if self.error is not None:
            why = f"it ended {result.status} ({self.error.code}): {self.error.message}"
        elif result.status in (Status.input_required, Status.auth_required):
            why = f"the peer is waiting ({result.status}); continue the same session"
        else:
            why = "no output_schema was given. Give one: run(..., output_schema=Report)"
        super().__init__(f"The run has no typed output: {why}")


#: What ``RunResult`` holds until a typed output is set.
_NO_OUTPUT: Any = object()


@dataclass
class RunResult:
    """What a run returns (and what a stream ends with).

    A run that failed or was cancelled is a result too: read ``status`` and ``error``, or
    call :meth:`raise_for_status`.
    """

    #: How it ended.
    status: Status
    #: The agent's final answer: what it wrote after its last step, without what it said
    #: on the way there (:attr:`transcript_text` has that too).
    text: str
    session_id: str
    error: ErrorInfo | None = None
    #: The plugins trusted for the run.
    trusted: list[str] = field(default_factory=list)
    #: What a tool or an offer asked and got its declared answer without a person: question
    #: and answer.
    approved: list[dict[str, Any]] = field(default_factory=list)
    #: What needed a person and none was there (a connector offer): ``what``, ``why``,
    #: ``reason`` (``unattended_no_person``), the asking ``session_id`` and ``refused_at``.
    refused: list[dict[str, Any]] = field(default_factory=list)
    #: The questions of trust nobody was there for, and what the setting ``unattended_trust``
    #: answered. Each has ``about`` (``plugin``, ``host``, ``folder``, ...), ``subject``,
    #: ``question``, ``plugin``, ``hook``, ``answer`` (``accept`` or ``refuse``), ``reason``,
    #: ``session_id``, ``at``, ``last_at`` and ``times``.
    unattended_answers: list[dict[str, Any]] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    #: The completed message; ``session.rewind(to=...)`` takes it. If a Stop hook
    #: elicited a duplicate, ``text`` reads the original answer without repeating it here.
    message_id: str = ""
    #: Everything the agent wrote in the final message: what it said before and between
    #: its tool calls, then the answer.
    transcript_text: str = ""
    #: How long the run took, from when CLIO was ready to its end.
    duration_s: float = 0.0
    #: The trace the server exported the run in, at the telemetry collector: the caller's own
    #: when the run was given one. Empty when the server exports none.
    trace_id: str = ""
    #: Every setting the run had, with its value and where it came from.
    settings: dict[str, Any] = field(default_factory=dict)
    _records: RunRecords | None = field(default=None, repr=False, compare=False)
    #: The server's record of the typed result: ``{"value": ..., "corrections": 0}``.
    _submitted: dict[str, Any] | None = field(default=None, repr=False, compare=False)
    _output: Any = field(default=_NO_OUTPUT, repr=False, compare=False)

    @property
    def output(self) -> Any:
        """The typed result: a value of the run's ``output_schema``.

        Raises:
            OutputUnavailable: The run produced none: it failed (``error`` says why), or no
                ``output_schema`` was given.
        """

        if self._output is _NO_OUTPUT:
            raise OutputUnavailable(self)
        return self._output

    @property
    def completed(self) -> bool:
        """Whether the run completed rather than failing, being cancelled or awaiting input."""

        return self.status == Status.completed

    def raise_for_status(self) -> RunResult:
        """Raise :class:`RunFailed` unless the run completed; else return this result."""

        if not self.completed:
            raise RunFailed(self)
        return self

    @cached_property
    def artifacts(self) -> list[Artifact]:
        """Every artifact of the session's tree, newest first (fetched when first read)."""

        return self._records.artifacts() if self._records else []

    @cached_property
    def changes(self) -> list[Change]:
        """The files the run changed, its subagents' included, oldest change first
        (fetched when first read).

        These are the files the agent's calls named and the artifacts the session already
        knew, whether a file tool, a command or code changed them. A file that code wrote
        without the call naming it is listed once it is registered as an artifact.
        """

        return self._records.changes() if self._records else []

    @cached_property
    def tasks(self) -> list[RunTask]:
        """The subagents and background work the run started (fetched when first read)."""

        return self._records.tasks() if self._records else []

    def trace(self, scope: str | None = None, limit: int = 500) -> list[TraceEvent]:
        """The session's newest ``limit`` trace events (at most 2000), oldest first.

        ``scope`` keeps one namespace, such as ``"tool."`` or ``"turn.completed"``.
        """

        if self._records is None:
            return []
        client = _open_client(self._records.client, "the trace")
        rows = client.sessions.trace(self.session_id, scope=scope or "", limit=limit)
        return [TraceEvent.from_row(row) for row in rows]

    def provenance(self) -> dict[str, Any]:
        """The session tree's execution provenance: what ran, on what, with what."""

        if self._records is None:
            return {}
        client = _open_client(self._records.client, "the provenance")
        return client.sessions.provenance(self.session_id)

    def context_frames(self) -> list[dict[str, Any]]:
        """What the model was given on each of the session's turns (the newest 200)."""

        if self._records is None:
            return []
        client = _open_client(self._records.client, "the context frames")
        return client.sessions.context_frames(self.session_id)


__all__ = [
    "Artifact",
    "Change",
    "OutputUnavailable",
    "RunRecords",
    "RunResult",
    "RunTask",
    "TraceEvent",
    "Usage",
    "final_answer",
    "moment",
]
