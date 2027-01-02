"""What saving a proposal does: the files, their versions, and what the agent is told.

The person pressed Save, so the person is the author: of the files on disk, of the versions kept
of them and of the change in the conversation's record. The page and its plugin only wrote the
sentence. A save replaces every file of the proposal or none (:mod:`clio_agent.tools.fs_replace`),
keeps what was there as an earlier version, and is told to the conversation's agent before its
next step. Without a conversation there is nobody to tell, and the rest is the same.

A view on a version of an artifact saves the file that version is of, as its next version. What is
in no file of the workspace, such as an attached file, is saved as a new one in the workspace's
folder, and never over another.
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import shutil
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from clio_agent.gact.views.contract import (
    ArtifactSource,
    ConflictKeep,
    OpenedFile,
    ProposalReview,
    ProposedChange,
    ResourceSource,
    SaveOutcome,
    SaveRequest,
    WorkspaceFileSource,
)
from clio_agent.gact.views.protocol import (
    ArtifactFile,
    CompanionFile,
    FileTarget,
    OpenFile,
    ProposalState,
    ViewErrorReason,
    ViewProtocolError,
)

if TYPE_CHECKING:
    from clio_agent.gact.artifacts.change_tracking import FileChange
    from clio_agent.gact.views.openings import OpenView
    from clio_agent.gact.views.proposals import Proposal

__all__ = ["SAVE_SOURCE", "Place", "free_name", "place_of", "review", "save"]

#: The injection that tells the agent.
SAVE_SOURCE = "view_save"
#: The largest file whose change is shown line by line; a larger one is told by its size.
MAX_DIFF_BYTES = 256 * 1024

#: One save at a time: what was compared is what is replaced.
_SAVING = threading.Lock()


@dataclass(frozen=True)
class Place:
    """A file a page may propose, and the version its edits began from."""

    path: Path
    #: Empty: the page found no such file.
    base: str
    #: The version of an artifact it was named by.
    artifact: str = ""


def _refused(message: str) -> ViewProtocolError:
    return ViewProtocolError(ViewErrorReason.refused, message)


def _now(path: Path) -> OpenedFile | None:
    from clio_agent.gact.views.openings import on_disk  # noqa: PLC0415 - it needs the reads

    try:
        return on_disk(path) if path.is_file() else None
    except FileNotFoundError:
        return None


def _new_place(app: Any, view: OpenView, name: str, artifact: str = "") -> Place:
    """A new file in the workspace's folder, for what is in none of its files."""
    path = Path(_root(app, view.opening.workspace_id)) / Path(name.replace("\\", "/")).name
    return Place(free_name(path) if path.exists() else path, "", artifact)


def _artifact_place(app: Any, view: OpenView, name: str) -> Place:
    """The file the artifact ``name`` is of. Its edits began from that version of it."""
    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415
    from clio_agent.gact.views.file_reads import still_holds  # noqa: PLC0415

    found = get_registry(app).get_by_artifact_id(name)
    if found is None or found[0].workspace_id != view.opening.workspace_id:
        raise ViewProtocolError(
            ViewErrorReason.not_found, f"artifact:{name} is no artifact of this workspace."
        )
    record, version = found
    path = Path(version.path)
    root = Path(_root(app, view.opening.workspace_id)).resolve()
    if not version.path or not path.resolve().is_relative_to(root):
        return _new_place(app, view, record.name, version.artifact_id)
    now = _now(path)
    same = now is not None and still_holds(path, version.evidence.sha256 or "")
    return Place(path, now.version if now and same else version.artifact_id, version.artifact_id)


def place_of(app: Any, view: OpenView, target: FileTarget, version: str | None) -> Place:
    """Where a proposed file goes.

    Args:
        app: The app.
        view: The opening.
        target: The file as the page names it.
        version: The version the page edited.

    Raises:
        ViewProtocolError: ``not_found`` or ``not_declared`` for a file the page may not name,
            ``refused`` for one CLIO does not write, with why.
    """
    from clio_agent.gact.views.file_reads import opened_paths  # noqa: PLC0415
    from clio_agent.gact.views.selection import matches_file_pattern  # noqa: PLC0415

    if isinstance(target, ArtifactFile):
        place = _artifact_place(app, view, target.uri.removeprefix("artifact:"))
    elif isinstance(target, OpenFile) and isinstance(view.file, ArtifactSource):
        place = _artifact_place(app, view, view.file.id)
    elif isinstance(target, OpenFile) and isinstance(view.file, ResourceSource):
        assert view.opening.file is not None
        place = _new_place(app, view, view.opening.file.name)
    else:
        path = _in_folder(app, view)
        if isinstance(target, CompanionFile):
            patterns = view.source.companions
            if target.name == path.name or not any(
                matches_file_pattern(pattern, target.name) for pattern in patterns
            ):
                raise ViewProtocolError(
                    ViewErrorReason.not_declared,
                    f"{target.name} is no companion of this viewer. A page saves the open file "
                    "and the files beside it that its companions=[...] names.",
                )
            path = opened_paths(app, view).get(target.name) or path.parent / target.name
        place = Place(path, version or "")
    _refuse_unless_writable(app, view, place.path)
    return place


def _in_folder(app: Any, view: OpenView) -> Path:
    """The open file in the folder its companions are in."""
    from clio_agent.gact.views.file_reads import file_path, folder_file  # noqa: PLC0415

    if view.file is None or isinstance(view.file, WorkspaceFileSource):
        return file_path(app, view)
    if not (path := folder_file(app, view)):
        raise ViewProtocolError(
            ViewErrorReason.not_found,
            "This version is in no folder of the workspace, so nothing is beside it.",
        )
    return Path(_root(app, view.opening.workspace_id)) / path


def _refuse_unless_writable(app: Any, view: OpenView, path: Path) -> None:
    """Refuse a file that no work in this workspace may write, whoever asks."""
    from clio_agent.gact.permission_gate import _policy_action_for_tool  # noqa: PLC0415
    from clio_agent.runtime.protected_folders import clio_closed  # noqa: PLC0415
    from clio_agent.tools.execution import tool_workspace_context  # noqa: PLC0415
    from clio_agent.tools.file_policy import FilePolicyError, validate_write_path  # noqa: PLC0415

    workspace_id = view.opening.workspace_id
    try:
        with tool_workspace_context(_root(app, workspace_id)):
            target = validate_write_path(str(path), field="path")
    except FilePolicyError as exc:
        raise _refused(f"{path.name} cannot be saved here. {exc.message}") from exc
    closed, readable = clio_closed()
    if any(target.is_relative_to(place) for place in closed) and not any(
        target.is_relative_to(place) for place in readable
    ):
        raise _refused(f"{path.name} cannot be saved here. CLIO keeps its own files there.")
    if path.exists() and not os.access(path, os.W_OK):
        raise _refused(f"{path.name} is read-only.")
    # The person's save is under no mode of the agent, only under the rules about the place.
    action = _policy_action_for_tool(
        app,
        session_id=view.opening.session_id or "",
        session=SimpleNamespace(workspace_id=workspace_id),
        tool_name="fs_write_file",
        args={"path": str(target)},
    )
    if action == "deny":
        raise _refused(f"{path.name} cannot be saved here. A permission rule closes it to writing.")


def _root(app: Any, workspace_id: str) -> str:
    return str(app.state.workspaces.get(workspace_id).root_path)


def _diff(place: Place, now: OpenedFile | None, source: Path, size: int) -> str:
    """The lines that change; empty for a large file, for what is not text, and for a 3D model,
    whose text no person reads."""
    from clio_agent.tools.file_diff import unified_file_diff  # noqa: PLC0415

    if max(size, now.size if now else 0) > MAX_DIFF_BYTES:
        return ""
    if (mimetypes.guess_type(place.path.name)[0] or "").startswith("model/"):
        return ""
    try:
        before = place.path.read_bytes().decode("utf-8") if now else ""
        after = source.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return ""
    if "\0" in before or "\0" in after:
        return ""
    return unified_file_diff(before, after, place.path.name)


def _same(place: Place, now: OpenedFile | None, source: Path, size: int) -> bool:
    if now is None or now.size != size:
        return False
    with place.path.open("rb") as one, source.open("rb") as other:
        return hashlib.file_digest(one, "sha256").digest() == (
            hashlib.file_digest(other, "sha256").digest()
        )


def _seen(proposal: Proposal) -> str:
    """Names the versions the files of ``proposal`` have now."""
    rows = []
    for file in proposal.files:
        now = _now(file.place.path)
        rows.append(f"{file.place.path}\0{now.version if now else ''}")
    return hashlib.sha256("\0".join(rows).encode()).hexdigest()[:32]


def review(proposal: Proposal) -> ProposalReview:
    """What saving ``proposal`` would do to its files as they are now."""
    from clio_agent.gact.artifacts.cas import cas_max_file_bytes  # noqa: PLC0415

    # Read first: what is shown may only be newer than what is named, which a save then sees.
    seen, changes = _seen(proposal), []
    for file in proposal.files:
        now = _now(file.place.path)
        same = _same(file.place, now, file.source, file.size)
        changes.append(
            ProposedChange(
                name=file.place.path.name,
                size=file.size,
                size_now=now.size if now else None,
                diff="" if same else _diff(file.place, now, file.source, file.size),
                same=same,
                changed_since=not same and (now.version if now else "") != file.place.base,
                keeps_earlier=now is None or now.size <= cas_max_file_bytes(),
            )
        )
    return ProposalReview(
        proposal=proposal.id,
        review=seen,
        summary=proposal.summary,
        changes=changes,
    )


def free_name(path: Path) -> Path:
    """The name of a new file beside one that stays: ``Report (2).docx``."""
    number = 2
    while (beside := path.with_name(f"{path.stem} ({number}){path.suffix}")).exists():
        number += 1
    return beside


@dataclass(frozen=True)
class _Write:
    """One file of a save."""

    place: Place
    source: Path
    target: Path
    #: It changed since the page read it.
    changed_since: bool


def save(app: Any, view: OpenView, proposal: Proposal, request: SaveRequest) -> SaveOutcome:
    """Do what the person said, when it is about what they were shown.

    Raises:
        ViewProtocolError: ``refused`` when a file may not be written any more, and
            ``unavailable`` when the disk did not take one. Nothing was written, and the proposal
            is still there.
    """
    from clio_agent.gact.artifacts.call_changes import PERSON_SAVE  # noqa: PLC0415
    from clio_agent.gact.artifacts.change_tracking import (  # noqa: PLC0415
        FileChange,
        MadeBy,
        read_version,
    )
    from clio_agent.tools.execution import tool_workspace_context  # noqa: PLC0415
    from clio_agent.tools.file_policy import FilePolicyError  # noqa: PLC0415
    from clio_agent.tools.fs_replace import Replacement, replace_files  # noqa: PLC0415

    def conflict(shown: ProposalReview) -> SaveOutcome:
        return SaveOutcome(state=ProposalState.conflict, files=[], conflict=shown, message="")

    with _SAVING, tempfile.TemporaryDirectory(prefix="clio-save-") as folder:
        shown = review(proposal)
        undecided = request.keep is None and any(row.changed_since for row in shown.changes)
        if shown.review != request.review or undecided:
            return conflict(shown)
        writes = []
        for file, change in zip(proposal.files, shown.changes, strict=True):
            if change.same:
                continue
            path = file.place.path
            _refuse_unless_writable(app, view, path)
            beside = (
                change.changed_since
                and request.keep is ConflictKeep.both
                and change.size_now is not None
            )
            target = free_name(path) if beside else path
            writes.append(_Write(file.place, file.source, target, change.changed_since))
        try:
            changes = [
                FileChange(
                    write.target,
                    _earlier(write.target, Path(folder) / str(index)),
                    None,
                    f"save_{proposal.id}",
                    PERSON_SAVE,
                    MadeBy.person,
                )
                for index, write in enumerate(writes)
            ]
            with tool_workspace_context(_root(app, view.opening.workspace_id)):
                done = replace_files(
                    [
                        Replacement(write.target, write.source, creates=change.before is None)
                        for write, change in zip(writes, changes, strict=True)
                    ],
                    unchanged=lambda: _seen(proposal) == shown.review,
                )
        except FilePolicyError as exc:
            raise _refused(exc.message) from exc
        except OSError as exc:
            raise ViewProtocolError(
                ViewErrorReason.unavailable, f"Nothing was saved: {exc.strerror or exc}."
            ) from exc
        if done is None:
            return conflict(review(proposal))
        for made, written in zip(changes, done, strict=True):
            made.after = read_version(made.path)
            made.notes = written.notes_to_wire()
        said = [note["message"] for made in changes for note in made.notes]
        if changes and (failed := _record(app, view, proposal, changes)):
            said.append(failed)
        message = " ".join(said)
    if writes:
        _tell_agent(app, view, proposal, writes)
    made_as = {
        write.place.path: (write.target, change)
        for write, change in zip(writes, changes, strict=True)
    }
    return SaveOutcome(
        state=ProposalState.saved,
        files=[
            _written(file.place, *made_as.get(file.place.path, (file.place.path, None)))
            for file in proposal.files
        ],
        conflict=None,
        message=message,
    )


def _earlier(path: Path, folder: Path) -> Any:
    """The version that is about to be replaced, with a copy of it when CLIO keeps one."""
    from clio_agent.gact.artifacts.cas import cas_max_file_bytes  # noqa: PLC0415
    from clio_agent.gact.artifacts.change_tracking import read_version  # noqa: PLC0415

    version = read_version(path)
    if version is None or version.size_bytes > cas_max_file_bytes():
        return version
    folder.mkdir()
    return replace(version, copy=Path(shutil.copy2(path, folder / path.name)))


def _written(place: Place, target: Path, change: FileChange | None) -> OpenedFile:
    """A file of a save as it is now; ``change`` is ``None`` for one that was so already."""
    after = change.after if change else None
    facts = _now(target)
    if facts is None:  # removed since, by somebody else
        size = after.size_bytes if after else 0
        kind = "application/octet-stream"
        facts = OpenedFile(name=target.name, media_type=kind, size=size, version="gone")
    if not place.artifact:
        return facts
    # Named by an artifact, it is read again by its new version.
    return facts.model_copy(update={"version": (after and after.artifact_id) or place.artifact})


def _record(app: Any, view: OpenView, proposal: Proposal, changes: list[FileChange]) -> str:
    """Keep the versions and the change, as the person's; what the person should know of it."""
    from clio_agent.gact.artifacts.call_changes import record_person_save  # noqa: PLC0415

    opening = view.opening
    failures = record_person_save(
        app,
        opening.session_id or "",
        opening.workspace_id,
        changes,
        f"save_{proposal.id}",
        {
            "files": [str(change.path) for change in changes],
            "view": opening.view,
            "title": opening.title,
            "plugin": "/".join(view.source.plugin),
            "summary": proposal.summary,
        },
    )
    if not failures:
        return ""
    details = "; ".join(dict.fromkeys(str(row["detail"]) for row in failures))
    return f"The file is saved, but its versions could not be recorded: {details}"


def _tell_agent(app: Any, view: OpenView, proposal: Proposal, writes: Sequence[_Write]) -> None:
    """Have the conversation's agent read what the person saved before its next step."""
    from clio_agent import injections  # noqa: PLC0415
    from clio_agent.gact.views.contract import ViewScope  # noqa: PLC0415
    from clio_agent.hooks import _waiting  # noqa: PLC0415

    opening = view.opening
    session_id = opening.session_id
    if session_id is None or opening.scope is not ViewScope.conversation:
        return
    root = Path(_root(app, opening.workspace_id)).resolve()

    def named(path: Path) -> str:
        real = path.resolve()
        return real.relative_to(root).as_posix() if real.is_relative_to(root) else str(real)

    beside = [write for write in writes if write.target != write.place.path]
    over = [write for write in writes if write.changed_since and write not in beside]
    text = injections.render(
        SAVE_SOURCE,
        {
            "files": ", ".join(named(write.target) for write in writes),
            "view": opening.title,
            "plugin": opening.plugin_title or view.source.plugin[1],
            "summary": " ".join(proposal.summary.split()).rstrip("."),
            "over": ", ".join(named(write.target) for write in over),
            "beside": ", ".join(named(write.place.path) for write in beside),
        },
        app=app,
        session_id=session_id,
    )
    if text:  # None: the person switched this reminder off
        _waiting.add_context(app.state.sessions, session_id, text, source=SAVE_SOURCE)
