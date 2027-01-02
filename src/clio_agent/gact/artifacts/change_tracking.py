"""Which files a session's calls changed, from the versions of the files it knows.

Nothing watches the file system and nothing scans a workspace. Two groups of files are
looked at, just before a call and just after it:

* the files the call **names**: a file tool's path, a declared output path, and every word
  of a shell command that can be a path
  (:func:`~clio_agent.gact.artifacts.shell_command_paths.command_named_paths`);
* the files the session already **knows**: the artifacts it wrote or read. A script that
  rewrites one without naming it is seen here.

A file's version is its content's sha256 up to ``artifacts.hash_max_file_bytes`` and a hash
of its size and modification time above it (:func:`~.hashing.metadata_hash`). A file whose
version differs is a change: ``created``, ``modified`` or ``deleted``. It is recorded as a
``file_change`` note on the call's TransformRecord, which the artifact index and the durable
event log already keep, so it outlives a restart. For a file that is, or by its type
becomes, an artifact, the version it had before is registered first and the version it has
now after it: the chain holds both, and the bytes of the earlier one when they are small
enough to keep.

A known file that changed while no call of the session ran is recorded too, with
``made_by: "unknown"``: the person, another program or another session did it. A command
that went on as a background task is checked again once its task has ended. A file the person
saved from a view of a plugin comes from the save itself, with ``made_by: "person"``
(:func:`person_saved`).

The state here is a cache of the registry's own records, rebuilt after a restart.
"""

from __future__ import annotations

import logging
import tempfile
import threading
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact.artifacts.designation import (
    ARTIFACT_SUFFIXES,
    grounded_output_paths,
    kind_for_path,
    server_cwd,
)
from clio_agent.gact.artifacts.external_inputs import (
    is_known_non_consuming_path_tool,
    is_non_writing_file_consumer,
)
from clio_agent.gact.artifacts.hashing import compute_identity, metadata_hash
from clio_agent.gact.artifacts.old_format_outputs import OldFormatLook
from clio_agent.gact.artifacts.records import ArtifactVersion, Custody, IdentityEvidence, Mechanism
from clio_agent.gact.artifacts.shell_command_paths import (
    command_named_paths,
    is_shell_tool,
    shell_start_folder,
)
from clio_agent.tools.fs_edit import FILE_WRITE_TOOLS, UNDO_CAPTURE_MAX_BYTES

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

#: The ``reason`` of a TransformRecord note that records one file change.
FILE_CHANGE_NOTE = "file_change"
#: Typed note: this call's changes could not be checked, so its record may miss some.
CHANGE_CHECK_FAILED = "file_change_check_failed"
#: The producer ``designation`` of a version a command or script wrote.
COMMAND_OUTPUT = "command-output"
#: The ``designation`` of the version a file had before a call changed it. The ``used-``
#: prefix is how every reader tells an observed input from something the session wrote.
BEFORE_CHANGE = "used-before-change"
#: The ``designation`` of a version the person saved from a view.
SAVED_BY_PERSON = "saved-by-person"
#: The activity name of the check at the end of a turn.
TURN_END_CHECK = "file_change_check"

BY_CONTENT = "content_hash"
BY_METADATA = "metadata_hash"

_CODE_TOOLS = frozenset({"run_code", "run_python"})
_MAX_KNOWN = 2000
_MAX_SESSIONS = 256


class MadeBy(StrEnum):
    """Who made a change, as its note says it."""

    agent = "agent"
    #: The person saved it from a view.
    person = "person"
    #: A file the session knew changed while none of its calls ran.
    unknown = "unknown"


@dataclass(frozen=True)
class FileVersion:
    """One version of a file, identified by content, or by metadata when it is large."""

    size_bytes: int
    mtime: float
    sha256: str | None = None
    #: The registered artifact version with these bytes, when there is one.
    artifact_id: str = ""
    #: The bytes, held only between the start and the end of one call.
    content: bytes | None = field(default=None, repr=False, compare=False)
    #: A copy of the file, held only while its save is recorded.
    copy: Path | None = field(default=None, repr=False, compare=False)

    def same_as(self, other: FileVersion | None) -> bool:
        """Whether both are the same version, by the strongest identity both have."""

        if other is None:
            return False
        if self.sha256 and other.sha256:
            return self.sha256 == other.sha256
        return (self.size_bytes, self.mtime) == (other.size_bytes, other.mtime)

    def to_note(self) -> dict[str, Any]:
        """The recorded form: the hash that identifies the version, and what it is of."""

        identity = (
            {"sha256": self.sha256}
            if self.sha256
            else {"metadata_hash": metadata_hash(self.size_bytes, self.mtime)}
        )
        artifact = {"artifact_id": self.artifact_id} if self.artifact_id else {}
        return {**identity, "size_bytes": self.size_bytes, "mtime": self.mtime, **artifact}


def read_version(
    path: Path, *, known: FileVersion | None = None, keep: bool = False
) -> FileVersion | None:
    """The version ``path`` has now, or ``None`` when no regular file is there.

    ``known`` is returned as it is when size and modification time have not moved, so an
    untouched file costs one ``stat``. ``keep`` also holds the bytes of a small file.
    """

    try:
        if not path.is_file():
            return None
        stat = path.stat()
        unmoved = known is not None and (known.size_bytes, known.mtime) == (
            stat.st_size,
            stat.st_mtime,
        )
        content = path.read_bytes() if keep and stat.st_size <= UNDO_CAPTURE_MAX_BYTES else None
        if unmoved and known is not None:
            return replace(known, content=content)
        evidence = compute_identity(path)
    except FileNotFoundError:
        return None
    return FileVersion(
        int(evidence.size_bytes or 0), float(evidence.mtime or 0.0), evidence.sha256, "", content
    )


@dataclass
class FileChange:
    """One change between two versions of a file."""

    path: Path
    before: FileVersion | None
    after: FileVersion | None
    call_id: str
    tool: str
    made_by: MadeBy = MadeBy.agent
    #: The bytes were in another file already: a copy or a move, and no new content.
    copied: bool = False
    #: What its writer said is worth knowing of it, as ``{"reason", "message"}``.
    notes: Sequence[Mapping[str, str]] = ()

    @property
    def kind(self) -> str:
        """``created``, ``modified`` or ``deleted``."""

        return "created" if self.before is None else "modified" if self.after else "deleted"

    def to_note(self, record_id: str, index: int, turn_id: str) -> dict[str, Any]:
        """The change as a note on the TransformRecord ``record_id``."""

        from clio_agent.gact.runtime.globals import _iso_from_epoch  # noqa: PLC0415

        versions = [v for v in (self.before, self.after) if v is not None]
        return {
            "reason": FILE_CHANGE_NOTE,
            "id": f"chg_{record_id}_{index}",
            "path": str(self.path),
            "kind": self.kind,
            "detected_by": BY_CONTENT if all(v.sha256 for v in versions) else BY_METADATA,
            "made_by": self.made_by.value,
            "before": self.before.to_note() if self.before else None,
            "after": self.after.to_note() if self.after else None,
            "call_id": self.call_id,
            "tool": self.tool,
            "turn_id": turn_id,
            "at": _iso_from_epoch(time.time()),
            **({"notes": [dict(note) for note in self.notes]} if self.notes else {}),
        }


@dataclass
class _Call:
    """A running call: when it began and the files it names, as they were then."""

    tool: str
    started_at: float
    before: dict[Path, FileVersion | None]
    outside: list[FileChange]


@dataclass
class _Background:
    """A command that went on as a task, and the files it named, as they were."""

    call_id: str
    tool: str
    args: dict[str, Any]
    handle: str
    before: dict[Path, FileVersion | None]


@dataclass
class SessionFiles:
    """What one session knows: its files' versions, running calls and background work."""

    known: dict[Path, FileVersion | None] = field(default_factory=dict)
    calls: dict[str, _Call] = field(default_factory=dict)
    background: list[_Background] = field(default_factory=list)
    loaded: bool = False
    #: The folders looked at for files a command left in an old format.
    old_formats: OldFormatLook = field(default_factory=OldFormatLook)
    #: Held while files are read, so two calls that end together report a change once.
    lock: threading.RLock = field(default_factory=threading.RLock)

    def learn(self, path: Path, version: FileVersion | None) -> None:
        """Keep ``version`` as the last one seen; new files stop at the bound."""

        if path in self.known or len(self.known) < _MAX_KNOWN:
            self.known[path] = replace(version, content=None, copy=None) if version else None
        else:
            logger.info("file not followed reason=too_many_known_files path=%s", path)


_SESSIONS_LOCK = threading.Lock()


def session_files(app: FastAPI, sid: str) -> SessionFiles:
    """The session's cache, loaded from the versions the registry holds for it."""

    with _SESSIONS_LOCK:
        sessions = getattr(app.state, "session_files", None)
        if sessions is None:
            sessions = app.state.session_files = {}
        files = sessions.pop(sid, None) or SessionFiles()
        sessions[sid] = files  # most recently used last
        for old in list(sessions)[: max(0, len(sessions) - _MAX_SESSIONS)]:
            if not sessions[old].calls and not sessions[old].background:
                del sessions[old]
    with files.lock:
        if not files.loaded:
            from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415

            for _record, version in get_registry(app).versions_produced_in([sid]):
                if version.path:
                    files.learn(Path(version.path), _version_of(version))
            files.loaded = True
    return files


def forget_session(app: FastAPI, sid: str) -> None:
    """Drop a deleted session's cache."""

    with _SESSIONS_LOCK:
        getattr(app.state, "session_files", {}).pop(sid, None)


def _version_of(version: ArtifactVersion) -> FileVersion:
    evidence = version.evidence
    return FileVersion(
        int(evidence.size_bytes or 0),
        float(evidence.mtime or 0.0),
        evidence.sha256,
        version.artifact_id,
    )


# --------------------------------------------------------------------------- #
# before and after a call
# --------------------------------------------------------------------------- #


def _workspace(app: FastAPI, sid: str, workspace_id: str = "") -> tuple[str, Path | None]:
    from clio_agent.gact.artifacts.minting import (  # noqa: PLC0415
        _session_workspace_id,
        _workspace_root,
    )

    workspace_id = workspace_id or _session_workspace_id(app, sid)
    return workspace_id, _workspace_root(app, workspace_id)


def _followed(path: Path, root: Path) -> bool:
    """Whether ``path`` is the session's work: in the workspace or a folder it was granted,
    and not in the workspace's shared scratch or CLIO's own state."""

    from clio_agent.runtime.sandbox_roots import granted_write_roots  # noqa: PLC0415

    try:
        resolved = path.resolve(strict=False)
    except OSError:
        return False
    if resolved.is_relative_to(root):
        return resolved.relative_to(root).parts[:1] != (".tmp",)
    return any(resolved.is_relative_to(folder) for folder in granted_write_roots(str(root)))


def is_session_work(app: FastAPI, sid: str, path: str | Path) -> bool:
    """Whether ``path`` is a file of the session's work (its workspace or a folder it was
    granted), which is what a change list is about. CLIO's own documents are not: a plan
    kept in CLIO's state is no change to the person's files."""

    _workspace_id, root = _workspace(app, sid)
    return root is not None and _followed(Path(path), root)


def _named(
    app: FastAPI, sid: str, tool: str, args: Mapping[str, Any], workspace_id: str, root: Path
) -> list[Path]:
    """The files a call names that it may write."""

    if is_shell_tool(tool):
        from clio_agent.tools.shell_read_only import shell_call_is_read_only  # noqa: PLC0415

        if shell_call_is_read_only(args):
            return []
        base = Path(shell_start_folder(app, sid, workspace_id) or root).expanduser()
        paths: Iterable[Path] = command_named_paths(args, base)
    elif tool in FILE_WRITE_TOOLS:
        paths = [Path(str(args.get("path") or "")).expanduser()]
        paths = [path if path.is_absolute() else root / path for path in paths if path.name]
    else:
        paths = [Path(path) for path in grounded_output_paths(args, tool).values()]
    resolved = (path.resolve(strict=False) for path in paths if path.is_absolute())
    return [path for path in dict.fromkeys(resolved) if _followed(path, root)]


def _may_write_unnamed(tool: str) -> bool:
    """Whether a call can change a file it does not name: a command, code, or a program
    serving tools on this machine."""

    if is_non_writing_file_consumer(tool) or is_known_non_consuming_path_tool(tool):
        return False
    short = tool.rsplit(".", 1)[-1]
    return is_shell_tool(tool) or short in _CODE_TOOLS or bool(server_cwd(tool))


def runs_programs(tool: str, args: Mapping[str, Any]) -> bool:
    """Whether a call is a command or code that may write files it does not name."""

    if is_shell_tool(tool):
        from clio_agent.tools.shell_read_only import shell_call_is_read_only  # noqa: PLC0415

        return not shell_call_is_read_only(args)
    return tool.rsplit(".", 1)[-1] in _CODE_TOOLS


def session_root(app: FastAPI, sid: str) -> Path | None:
    """The folder of the session's workspace."""

    return _workspace(app, sid)[1]


def _moved(files: SessionFiles, skip: Iterable[Path] = ()) -> Iterator[tuple[Path, Any, Any]]:
    """The known files whose version is not the last one seen: ``(path, before, after)``.

    A file a running background command names is left until that command ends.
    """

    skipped = set(skip).union(*(work.before for work in files.background))
    for path, before in list(files.known.items()):
        if path in skipped:
            continue
        after = read_version(path, known=before)
        if after is None and before is None:
            continue
        if after is None or not after.same_as(before):
            yield path, before, after
        elif after != before:  # touched, or carried over with its artifact id
            files.learn(path, replace(after, artifact_id=before.artifact_id if before else ""))


def begin_call(app: FastAPI, sid: str, tool: str, args: Mapping[str, Any], call_id: str) -> None:
    """Look at the files a call names, and at the known files when no other call runs.

    A failure is logged here, and :func:`finish_call` then raises for the call, whose
    record says that its changes are not known.
    """

    try:
        workspace_id, root = _workspace(app, sid)
        if root is None:
            return
        files = session_files(app, sid)
        with files.lock:
            outside: list[FileChange] = []
            if not files.calls:
                for path, before, after in _moved(files):
                    outside.append(FileChange(path, before, after, call_id, tool, MadeBy.unknown))
                    files.learn(path, after)
            started = time.time()
            before_call = {
                path: read_version(path, known=files.known.get(path), keep=True)
                for path in _named(app, sid, tool, args, workspace_id, root)
            }
            files.calls[call_id] = _Call(tool, started, before_call, outside)
    except Exception:  # noqa: BLE001 - the record of a call must never stop the call
        logger.warning("%s session=%s call_id=%s", CHANGE_CHECK_FAILED, sid, call_id, exc_info=True)


def finish_call(
    app: FastAPI,
    sid: str,
    tool: str,
    args: Mapping[str, Any],
    call_id: str,
    result: Any,
    *,
    contended: bool,
) -> list[FileChange]:
    """The changes a finished call shows, oldest first; the cache then holds the new state.

    ``contended``: another session is working in the same workspace, so a known file this
    call did not name can not be said to be its work.
    """

    root = _workspace(app, sid)[1]
    files = session_files(app, sid)
    with files.lock:
        call = files.calls.pop(call_id, None)
        if root is None:
            return []
        if call is None:
            raise LookupError("the call's files were not looked at before it ran")
        window = min([call.started_at, *(other.started_at for other in files.calls.values())])
        changes = [*call.outside, *_finished_background(app, sid, files)]
        handle = _task_handle(result)
        if handle and _task_runs(app, handle):
            files.background.append(_Background(call_id, tool, dict(args), handle, call.before))
            return changes
        named = _named_by_now(app, sid, tool, args, call.before)
        made = _compare(files, named, call_id, tool)
        record = result.get("structuredContent", result) if isinstance(result, Mapping) else None
        if isinstance(record, Mapping) and record.get("notes") and record.get("written_path"):
            for change in made:
                if change.path == Path(str(record["written_path"])):
                    change.notes = record["notes"]
        changes += made
        if _may_write_unnamed(tool):
            for path, before, after in _moved(files, named):
                in_call = after is None or before is None or after.mtime >= window
                made_by = MadeBy.agent if in_call and not contended else MadeBy.unknown
                changes.append(FileChange(path, before, after, call_id, tool, made_by))
                files.learn(path, after)
        there = {version.sha256 for version in call.before.values() if version} - {None}
        for change in changes:
            change.copied = change.after is not None and change.after.sha256 in there
        return changes


def finish_turn(app: FastAPI, sid: str, check_id: str) -> list[FileChange]:
    """What a turn's last call could not show yet: its background commands that ended, the
    calls that were cut off, and known files changed since."""

    files = session_files(app, sid)
    with files.lock:
        changes = _finished_background(app, sid, files)
        for call_id, call in files.calls.items():
            changes += [*call.outside, *_compare(files, call.before, call_id, call.tool)]
        files.calls.clear()
        for path, before, after in _moved(files):
            changes.append(
                FileChange(path, before, after, check_id, TURN_END_CHECK, MadeBy.unknown)
            )
            files.learn(path, after)
    return changes


def person_saved(app: FastAPI, sid: str, changes: Iterable[FileChange]) -> None:
    """The person saved these files from a view: the session knows them as they are now, and a
    call that runs meanwhile is not taken for the one that changed them."""

    files = session_files(app, sid)
    with files.lock:
        for change in changes:
            files.learn(change.path, change.after)
            for before in [
                *(call.before for call in files.calls.values()),
                *(work.before for work in files.background),
            ]:
                if change.path in before:
                    before[change.path] = change.after


def _compare(
    files: SessionFiles, named: Mapping[Path, FileVersion | None], call_id: str, tool: str
) -> list[FileChange]:
    changes = []
    for path, before in named.items():
        after = read_version(path)
        if before is None and after is None:
            continue
        known = files.known.get(path)
        if before is not None and known is not None and before.same_as(known):
            before = replace(before, artifact_id=known.artifact_id)
        if after is not None and after.same_as(before):
            if path in files.known:
                files.learn(path, before)
            continue
        changes.append(FileChange(path, before, after, call_id, tool))
        files.learn(path, after)
    return changes


def _named_by_now(
    app: FastAPI,
    sid: str,
    tool: str,
    args: Mapping[str, Any],
    before: dict[Path, FileVersion | None],
) -> dict[Path, FileVersion | None]:
    """``before``, and what a command's patterns and folders match only since it ran."""

    workspace_id, root = _workspace(app, sid)
    if root is None or not before or not is_shell_tool(tool):
        return before
    now = _named(app, sid, tool, args, workspace_id, root)
    return {**dict.fromkeys(path for path in now if path not in before), **before}


def _finished_background(app: FastAPI, sid: str, files: SessionFiles) -> list[FileChange]:
    changes: list[FileChange] = []
    for work in list(files.background):
        if _task_runs(app, work.handle):
            continue
        files.background.remove(work)
        named = _named_by_now(app, sid, work.tool, work.args, work.before)
        changes += _compare(files, named, work.call_id, work.tool)
    return changes


def _task_runs(app: FastAPI, handle: str) -> bool:
    history = getattr(app.state, "task_history", None)
    task = history.task_snapshot(handle) if history is not None else None
    return task is not None and task.terminal_at is None


def _task_handle(result: Any) -> str:
    """The handle of the task a command went on as, or ``""`` when the command ended."""

    if not isinstance(result, Mapping):
        return ""
    body = result.get("structuredContent", result)
    return str(body.get("handle") or "") if isinstance(body, Mapping) else ""


# --------------------------------------------------------------------------- #
# the artifact versions behind the changes
# --------------------------------------------------------------------------- #


def register_versions(
    app: FastAPI,
    sid: str,
    changes: list[FileChange],
    *,
    declared: Iterable[Path] = (),
    turn_id: str = "",
    trace_id: str = "",
    workspace_id: str = "",
) -> list[ArtifactVersion]:
    """Register the version before and after each change of a file that is an artifact.

    A file is one when the session already registered it, or when its type is one of
    ``ARTIFACT_SUFFIXES``, or when the person saved it. Any other changed file is on the call's
    record only. ``workspace_id`` is for a save outside any conversation. The version
    after a change to a ``declared`` path is left to the seam that registers a tool's
    declared outputs. Returns the versions the changes produced.
    """

    workspace_id, root = _workspace(app, sid, workspace_id)
    if root is None:
        return []
    own = set(declared)
    minted: list[ArtifactVersion] = []
    for change in changes:
        path, before = change.path, change.before
        tracked = bool(before and before.artifact_id)
        kept = tracked or change.made_by is MadeBy.person
        if not kept and path.suffix.lower() not in ARTIFACT_SUFFIXES:
            continue
        context = {"workspace_id": workspace_id, "turn_id": turn_id, "trace_id": trace_id}
        if before is not None and not tracked:
            version = _register(app, sid, change, before, root, BEFORE_CHANGE, **context)
            change.before = replace(before, artifact_id=version.artifact_id) if version else before
        if change.after is None or path in own:
            continue
        version = _register(app, sid, change, change.after, root, COMMAND_OUTPUT, **context)
        if version is not None:
            change.after = replace(change.after, artifact_id=version.artifact_id)
            minted.append(version)
    note_versions(app, sid, changes)
    return minted


def note_versions(
    app: FastAPI, sid: str, changes: Iterable[FileChange], minted: Iterable[ArtifactVersion] = ()
) -> None:
    """Name the registered version of each change's current state, here and in the cache."""

    if not sid:
        return
    by_path = {Path(version.path).resolve(strict=False): version for version in minted}
    files = session_files(app, sid)
    with files.lock:
        for change in changes:
            version = by_path.get(change.path)
            if version is not None and change.after is not None and not change.after.artifact_id:
                change.after = replace(change.after, artifact_id=version.artifact_id)
            if change.after is not None and change.after.same_as(files.known.get(change.path)):
                files.learn(change.path, change.after)


def learn_edges(app: FastAPI, sid: str, record: Any) -> None:
    """Follow from now on the files a recorded call read or wrote."""

    _workspace_id, root = _workspace(app, sid)
    files = session_files(app, sid)
    with files.lock:
        for edge in [*record.used, *record.generated]:
            path = Path(edge.path) if edge.path and (edge.sha256 or edge.artifact_id) else None
            if path is None or root is None or not path.is_absolute():
                continue
            path = path.resolve(strict=False)
            known = files.known.get(path)
            if (known is not None and known.artifact_id) or not _followed(path, root):
                continue
            now = read_version(path, known=known)
            if now is not None and (not edge.sha256 or now.sha256 == edge.sha256):
                files.learn(path, replace(now, artifact_id=edge.artifact_id))


def _register(
    app: FastAPI,
    sid: str,
    change: FileChange,
    version: FileVersion,
    root: Path,
    designation: str,
    *,
    workspace_id: str,
    turn_id: str,
    trace_id: str,
) -> ArtifactVersion | None:
    """Register one version, keeping its bytes in the artifact store when they are at hand."""

    from clio_agent.gact.artifacts.minting import (  # noqa: PLC0415
        artifact_name_for_path,
        mint_artifact_outcome,
    )
    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415
    from clio_agent.gact.artifacts.storage import ingest_artifact_identity  # noqa: PLC0415

    observed = designation == BEFORE_CHANGE
    by_agent = change.made_by is MadeBy.agent
    by_person = change.made_by is MadeBy.person
    ingested = None
    if not observed:
        ingested = ingest_artifact_identity(app, change.path, workspace_root=root)
    elif version.content is not None:
        with tempfile.TemporaryDirectory(prefix="clio-version-") as folder:
            copy = Path(folder) / change.path.name
            copy.write_bytes(version.content)
            ingested = ingest_artifact_identity(app, copy, workspace_root=root)
    elif version.copy is not None:
        ingested = ingest_artifact_identity(app, version.copy, workspace_root=root)
    evidence = (
        IdentityEvidence.hashed_at_use(
            sha256=version.sha256, size_bytes=version.size_bytes, mtime=version.mtime
        )
        if version.sha256
        else IdentityEvidence.stat_pinned(size_bytes=version.size_bytes, mtime=version.mtime)
    )
    if ingested is not None and ingested.evidence.sha256 != version.sha256:
        logger.info("artifact mint skipped reason=changed_since_checked path=%s", change.path)
        return None
    name = artifact_name_for_path(change.path)
    if by_person:
        # A path is one artifact, whoever named it first; two files may share a base name.
        known = get_registry(app).find_version_by_path(workspace_id, str(change.path))
        if known is not None:
            name = known[0].name
        elif change.path.is_relative_to(root):
            name = change.path.relative_to(root).as_posix()
    if change.before is not None and change.before.artifact_id:
        found = get_registry(app).get_by_artifact_id(change.before.artifact_id)
        if found is not None:
            name, workspace_id = found[0].name, found[0].workspace_id
    record = get_registry(app).get(workspace_id, name)
    earlier = record.version_for_sha(version.sha256) if record is not None else None
    # Back to an older version's bytes: a new head, never a silent step back in the chain.
    returned = earlier is not None and record is not None and record.head is not earlier
    outcome = mint_artifact_outcome(
        app,
        sid,
        name=name,
        workspace_id=workspace_id,
        evidence=evidence,
        kind=kind_for_path(change.path),
        # CLIO wrote what the person saved, so the write itself is the evidence.
        mechanism=Mechanism.HARNESS if by_person and not observed else Mechanism.CHANGE_FEED,
        producer={
            "designation": designation
            if by_agent or observed
            else SAVED_BY_PERSON
            if by_person
            else "reconcile-observed",
            "session_id": sid,
            "turn_id": turn_id,
            **({"made_by": MadeBy.person.value} if by_person and not observed else {}),
            **({"call_id": change.call_id, "tool": change.tool} if by_agent or by_person else {}),
        },
        path=str(change.path),
        turn_id=turn_id,
        trace_id=trace_id,
        # What was there before, and what someone else wrote, is not this call's product.
        producing=not observed and by_agent and not returned,
        attach=False,
        custody=Custody.WORKSPACE_REFERENCED if ingested is None else ingested.custody,
        ingested=ingested,
        not_ingested_size=None if ingested is None else ingested.not_ingested_size,
    )
    return outcome.version if outcome is not None else None


__all__ = [
    "BEFORE_CHANGE",
    "BY_CONTENT",
    "BY_METADATA",
    "CHANGE_CHECK_FAILED",
    "COMMAND_OUTPUT",
    "FILE_CHANGE_NOTE",
    "SAVED_BY_PERSON",
    "TURN_END_CHECK",
    "FileChange",
    "FileVersion",
    "MadeBy",
    "begin_call",
    "finish_call",
    "finish_turn",
    "forget_session",
    "learn_edges",
    "note_versions",
    "person_saved",
    "read_version",
    "register_versions",
    "runs_programs",
    "session_files",
    "session_root",
    "is_session_work",
]
