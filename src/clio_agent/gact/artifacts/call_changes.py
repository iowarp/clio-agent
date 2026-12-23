"""The file changes of a tool call and of a turn's end, put on the artifact record.

:mod:`~clio_agent.gact.artifacts.change_tracking` finds the changes; this module registers
their versions and gives the call's TransformRecord its ``file_change`` notes. A check that
fails is a typed ``file_change_check_failed`` note, so a list that may miss a change says so.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from clio_agent.gact.artifacts.change_tracking import (
    CHANGE_CHECK_FAILED,
    TURN_END_CHECK,
    FileChange,
    finish_call,
    finish_turn,
    learn_edges,
    note_versions,
    register_versions,
)
from clio_agent.gact.artifacts.records import ArtifactVersion

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)


@dataclass
class ObservedChanges:
    """What one check found: the changes, the versions they produced, and its failures."""

    record_id: str
    turn_id: str
    changes: list[FileChange] = field(default_factory=list)
    minted: list[ArtifactVersion] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)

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
        return [*rows, *self.failures]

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
) -> ObservedChanges:
    """Find what a finished call changed and register the versions before and after."""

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
    except Exception as exc:  # noqa: BLE001 - a turn that ran must still end
        observed.failed(exc)
    if not observed.changes and not observed.failures:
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


__all__ = ["ObservedChanges", "observe_changes", "record_turn_end_changes"]
