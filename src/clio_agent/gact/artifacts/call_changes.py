"""The file changes of a tool call and of a turn's end, put on the artifact record.

:mod:`~clio_agent.gact.artifacts.change_tracking` finds the changes; this module registers
their versions and gives the call's TransformRecord its ``file_change`` notes. A check that
fails is a typed ``file_change_check_failed`` note, so a list that may miss a change says so.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact.artifacts.change_tracking import (
    CHANGE_CHECK_FAILED,
    TURN_END_CHECK,
    FileChange,
    MadeBy,
    finish_call,
    finish_turn,
    learn_edges,
    note_versions,
    person_saved,
    register_versions,
    runs_programs,
    session_files,
    session_root,
)
from clio_agent.gact.artifacts.old_format_outputs import PARTLY_CHECKED
from clio_agent.gact.artifacts.records import ArtifactVersion
from clio_agent.runtime.old_formats import is_old_format, written_old

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

#: The activity name of a save the person made from a view.
PERSON_SAVE = "view.save"


@dataclass
class ObservedChanges:
    """What one check found: the changes, the versions they produced, and its failures."""

    record_id: str
    turn_id: str
    changes: list[FileChange] = field(default_factory=list)
    minted: list[ArtifactVersion] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)
    #: Old-format files a command made without naming them.
    left_behind: list[Path] = field(default_factory=list)

    @property
    def old_formats(self) -> list[dict[str, Any]]:
        """The files the call made or changed in a format CLIO only reads. They stay."""

        named = [
            change.path
            for change in self.changes
            if change.after is not None
            and change.made_by is MadeBy.agent
            and not change.copied
            and is_old_format(change.path)
        ]
        return [written_old(path) for path in dict.fromkeys([*named, *self.left_behind])]

    def look(self, app: FastAPI, sid: str, since: float | None, *, telling: bool = True) -> None:
        """Find the old-format files commands made without naming them, from ``since`` on or from
        where an earlier look has to go back to (:class:`OldFormatLook`)."""

        root = session_root(app, sid)
        if root is None:
            return
        files = session_files(app, sid)
        with files.lock:
            self.left_behind, complete = files.old_formats.made(
                root, since, running=bool(files.background), telling=telling
            )
        if not complete:
            self.failures.append({"reason": PARTLY_CHECKED, "detail": str(root)})

    def failed(self, exc: Exception) -> None:
        """Keep a check's failure as a typed note, once per record and step."""

        logger.warning("%s record=%s", CHANGE_CHECK_FAILED, self.record_id, exc_info=True)
        detail = f"{type(exc).__name__}: {exc}"[:300]
        self.failures.append({"reason": CHANGE_CHECK_FAILED, "detail": detail})

    def notes(
        self, app: FastAPI, sid: str, declared: list[ArtifactVersion]
    ) -> list[dict[str, Any]]:
        """The notes for the call's record; ``declared`` are the versions its declared
        outputs got."""

        try:
            note_versions(app, sid, self.changes, declared)
        except Exception as exc:  # noqa: BLE001 - the change is still recorded
            self.failed(exc)
        rows = [
            change.to_note(self.record_id, index, self.turn_id)
            for index, change in enumerate(self.changes)
        ]
        return [*rows, *self.old_formats, *self.failures]

    def follow(self, app: FastAPI, sid: str, record: Any) -> None:
        """Follow the files of the recorded call from now on."""

        if record is None:
            return
        try:
            learn_edges(app, sid, record)
        except Exception:  # noqa: BLE001 - later calls then check only what they name
            logger.warning("%s record=%s step=follow", CHANGE_CHECK_FAILED, self.record_id)


def observe_changes(
    app: FastAPI,
    sid: str,
    tool: str,
    args: Mapping[str, Any],
    call_id: str,
    result: Any,
    *,
    contended: bool,
    turn_id: str,
    trace_id: str,
    started_at: float | None = None,
) -> ObservedChanges:
    """Find what a finished call changed and register the versions before and after.

    ``started_at`` is when it began: a command's old-format files are looked for from then on,
    unless the workspace is ``contended``, where they may be another conversation's.
    """

    from clio_agent.gact.artifacts.designation import (  # noqa: PLC0415
        declared_output_files,
    )

    observed = ObservedChanges(call_id, turn_id)
    try:
        observed.changes = finish_call(app, sid, tool, args, call_id, result, contended=contended)
        observed.minted = register_versions(
            app,
            sid,
            observed.changes,
            declared=declared_output_files(tool, args, result),
            turn_id=turn_id,
            trace_id=trace_id,
        )
        if not contended:
            observed.look(app, sid, started_at if runs_programs(tool, args) else None)
    except Exception as exc:  # noqa: BLE001 - the record of a call must never break its turn
        observed.failed(exc)
    return observed


def record_turn_end_changes(app: FastAPI, sid: str, turn_id: str, trace_id: str) -> None:
    """Record what the turn's calls could not show, as an activity of its own when there
    is any: work of background commands that ended, and changes nobody has explained."""

    from clio_agent.gact.artifacts.minting import _session_workspace_id  # noqa: PLC0415
    from clio_agent.gact.artifacts.transforms import record_transform  # noqa: PLC0415

    observed = ObservedChanges(f"turn_end_{turn_id}", turn_id)
    try:
        observed.changes = finish_turn(app, sid, observed.record_id)
        observed.minted = register_versions(
            app, sid, observed.changes, turn_id=turn_id, trace_id=trace_id
        )
        observed.look(app, sid, None, telling=False)
    except Exception as exc:  # noqa: BLE001 - a turn that ran must still end
        observed.failed(exc)
    if not (observed.changes or observed.left_behind or observed.failures):
        return
    try:
        record_transform(
            app,
            sid,
            tool_name=TURN_END_CHECK,
            args={},
            call_id=observed.record_id,
            ok=True,
            result=None,
            minted=observed.minted,
            workspace_id=_session_workspace_id(app, sid),
            turn_id=turn_id,
            trace_id=trace_id,
            used_edges=[],
            change_notes=observed.notes(app, sid, []),
        )
    except Exception:  # noqa: BLE001 - a turn that ran must still end
        logger.warning(
            "%s session=%s turn=%s step=record", CHANGE_CHECK_FAILED, sid, turn_id, exc_info=True
        )


def record_person_save(
    app: FastAPI,
    sid: str,
    workspace_id: str,
    changes: list[FileChange],
    save_id: str,
    said: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Record what the person saved from a view: the versions before and after, by them.

    Args:
        app: The app.
        sid: The conversation the view is in; empty for none.
        workspace_id: The workspace the files are of.
        changes: The changes, whose ``after`` gets the id of the version it was registered as.
        save_id: Names the save, as a call's id names a call.
        said: What is kept with it: the view, its plugin and the sentence.

    Returns:
        The notes of what could not be recorded; empty when all of it was.
    """

    from clio_agent.gact.artifacts.transforms import record_transform  # noqa: PLC0415

    observed = ObservedChanges(save_id, "")
    try:
        observed.minted = register_versions(app, sid, changes, workspace_id=workspace_id)
        observed.changes = changes
        if any(change.after is None or not change.after.artifact_id for change in changes):
            raise LookupError("a saved file changed again before its version was registered")
    except Exception as exc:  # noqa: BLE001 - the files are saved; the caller says what is not
        observed.failed(exc)
    if sid:
        person_saved(app, sid, changes)
    try:
        record_transform(
            app,
            sid,
            tool_name=PERSON_SAVE,
            args=dict(said),
            call_id=save_id,
            ok=True,
            result=None,
            minted=observed.minted,
            workspace_id=workspace_id,
            used_edges=[],
            change_notes=observed.notes(app, sid, []),
        )
    except Exception as exc:  # noqa: BLE001 - as above
        observed.failed(exc)
    return observed.failures


__all__ = [
    "PERSON_SAVE",
    "ObservedChanges",
    "observe_changes",
    "record_person_save",
    "record_turn_end_changes",
]
