"""Move a user conversation to another workspace, keeping its session id.

``POST /v1/sessions/{sid}/move`` (:mod:`clio_agent.gact.routes.session_move`) owns
the HTTP contract; this module owns what moves with the conversation.

* **Moves:** the session row (``workspace_id``), and with it everything keyed by the
  session id: transcript, ARC context, context-file ledger, session-scoped
  permission policies, session memory, scratch, usage and metadata. The sessions
  the conversation owns move too: its delegated agent sessions and side sessions
  (kinds ``agent`` and ``lookup``), transitively, because they cannot be moved on
  their own and would otherwise be stranded in the old workspace. The session's
  agent-managed tool-output folder (spills and viewed-media snapshots) is relocated
  from the old workspace's state to the new one, so the conversation can still read
  what it viewed and deleting the session still removes it.
* **Stays:** user branches of the conversation (kind ``branch``): each is its own
  row in the conversation list and moves on its own. Workspace files, artifacts,
  resources, connected storage, workspace-scoped grants and policies, and
  workspace/project memory belong to the workspace and stay. References to them in
  the transcript are not rewritten; the next turn runs with the target workspace's
  root, grants, policies and project memory (a ``run_code`` kernel restarts there).
* **Conflicts:** a different file at the same managed name refuses the move before
  changing any owner. Recorded links stay intact and resolve in the current store.
"""

from __future__ import annotations

import logging
import os
import stat
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from clio_agent.gact.session_kind import session_kind
from clio_agent.gact.session_records import PageQuery, SessionMoveWriteError
from clio_agent.gact.session_tool_output import prior_output_keys
from clio_agent.paths import user_state_dir, workspace_key
from clio_agent.platform_paths import win_extended_path
from clio_agent.runtime import trace
from clio_agent.tools.servers.shell_spill_store import spill_directory

logger = logging.getLogger(__name__)

__all__ = [
    "MOVABLE_KINDS",
    "OWNED_KINDS",
    "TOOL_OUTPUT_RELOCATE_FAILED_REASON",
    "MoveResult",
    "ToolOutputMoveError",
    "active_work",
    "move_session",
    "needs_move",
    "owned_sessions",
]

#: Session kinds a person can move (the conversation list's rows).
MOVABLE_KINDS = frozenset({"conversation", "branch"})
#: Session kinds owned by their parent conversation, which move with it.
OWNED_KINDS = frozenset({"agent", "lookup"})
#: Typed reason when a moved session's tool-output folder could not be relocated.
TOOL_OUTPUT_RELOCATE_FAILED_REASON = "session_move_tool_output_relocate_failed"


@dataclass
class MoveResult:
    """What one move changed."""

    session: Any
    moved: list[Any] = field(default_factory=list)
    from_workspace_id: str = ""
    relocated_tool_output: list[str] = field(default_factory=list)


def owned_sessions(app: Any, sid: str) -> list[Any]:
    """Sessions owned by ``sid`` (agent and side sessions), transitively, oldest first.

    The walk stops at user branches and conversations: those are independent rows.
    """
    children = app.state.sessions.child_ids_by_parent()
    owned: list[Any] = []
    seen = {sid}
    frontier = [sid]
    while frontier:
        parent = frontier.pop(0)
        for child_id in reversed(children.get(parent, [])):
            if child_id in seen:
                continue
            seen.add(child_id)
            child = app.state.sessions.get(child_id)
            if child is None:
                query = PageQuery(ids=frozenset({child_id}), kinds=OWNED_KINDS, archived=None)
                if app.state.sessions.index.select(query):
                    raise SessionMoveWriteError
                continue
            if session_kind(child) not in OWNED_KINDS:
                continue
            owned.append(child)
            frontier.append(child_id)
    return owned


def needs_move(app: Any, row: Any, target: str) -> bool:
    """Check both the session body and the listing used to reopen it."""
    return row.workspace_id != target or not app.state.sessions.index.workspace_confirmed(
        row.id, target
    )


def active_work(app: Any, sessions: list[Any]) -> dict[str, list[str]]:
    """``{session id: [active task handles]}`` for each session with work in flight.

    Mirrors the session-delete guard: a running turn (the turn runner's slot) or an
    active task tree (delegations, background scripts). An admission check that has
    not admitted a turn is not work (``TurnRunner.working``).
    """
    busy: dict[str, list[str]] = {}
    runner = getattr(app.state, "turn_runner", None)
    history = getattr(app.state, "task_history", None)
    for session in sessions:
        handles = (
            sorted(history.tree_handles(session.id, active_only=True))
            if history is not None
            else []
        )
        if handles or (runner is not None and runner.working(session.id)):
            busy[session.id] = handles
    return busy


def _workspace_root(app: Any, workspace_id: str) -> str:
    workspace = app.state.workspaces.get(workspace_id) if workspace_id else None
    return str(getattr(workspace, "root_path", "") or "")


class ToolOutputMoveError(Exception):
    """The destination cannot safely receive the session's outputs."""


def _same_output(source: Path, target: Path) -> bool:
    """Compare actual bytes, not sizes, timestamps or cached comparisons."""
    if source.samefile(target):
        return True
    with source.open("rb") as left, target.open("rb") as right:
        while chunk := left.read(65536):
            if right.read(len(chunk)) != chunk:
                return False
        return not right.read(1)


def _check_entry(path: Path) -> int:
    info = path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise OSError(f"Refusing redirected tool output: {path}")
    return info.st_mode


def _undo_link(entry: Path, destination: Path) -> None:
    """Only undo a link we created, never a subsequent replacement."""
    try:
        if stat.S_ISREG(_check_entry(destination)) and entry.samefile(destination):
            destination.unlink()
    except OSError as exc:
        logger.warning("session move link rollback incomplete path=%s error=%r", destination, exc)


def _undo_directory(destination: Path) -> None:
    """A subsequent arrival must survive without masking a storage failure."""
    try:
        destination.rmdir()
    except OSError as exc:
        logger.warning(
            "session move directory rollback incomplete path=%s error=%r", destination, exc
        )


def _stage_tool_output(
    sid: str, old_root: str, new_root: str, undo: ExitStack
) -> list[tuple[Path, Path]]:
    """Publish without replacement, retaining every source until all sessions are ready."""
    if not old_root or not new_root:
        return []
    source = Path(win_extended_path(spill_directory(old_root, session_id=sid)))
    target = Path(win_extended_path(spill_directory(new_root, session_id=sid)))
    if source == target:
        return []
    if source.name != sid:
        raise OSError("Invalid tool output session")
    state = Path(win_extended_path(user_state_dir()))
    for folder in (source, target):
        path = state
        for part in folder.relative_to(state).parts:
            path = path / part
            try:
                if not stat.S_ISDIR(_check_entry(path)):
                    raise NotADirectoryError(str(path))
            except FileNotFoundError:
                if folder == source:
                    return []
                break

    entries = [(source, target)]
    for entry, destination in entries:
        mode = _check_entry(entry)
        if stat.S_ISDIR(mode):
            try:
                destination.mkdir(parents=True)
            except FileExistsError:
                if not stat.S_ISDIR(_check_entry(destination)):
                    raise
            else:
                undo.callback(_undo_directory, destination)
            entries.extend((child, destination / child.name) for child in entry.iterdir())
        elif stat.S_ISREG(mode):
            try:
                # Both stores are under the same managed state root. A hard link
                # publishes atomically without copying or replacing a competing file.
                os.link(entry, destination)
            except FileExistsError:
                if not stat.S_ISREG(_check_entry(destination)) or not _same_output(
                    entry, destination
                ):
                    raise FileExistsError(
                        f"Different tool output already exists: {destination}"
                    ) from None
            else:
                undo.callback(_undo_link, entry, destination)
        else:
            raise OSError(f"Not a regular tool output: {entry}")
    return entries


def _retire_tool_output(entries: list[tuple[Path, Path]]) -> None:
    """Never recursively remove late arrivals or a source whose duplicate changed."""
    for entry, destination in reversed(entries):
        if stat.S_ISDIR(_check_entry(entry)):
            entry.rmdir()
        elif stat.S_ISREG(_check_entry(destination)) and _same_output(entry, destination):
            entry.unlink()
        else:
            raise OSError(f"Tool output changed during move: {entry}")


def move_session(
    app: Any, session: Any, target_workspace_id: str, owned: list[Any] | None = None
) -> MoveResult:
    """Re-home ``session`` and the sessions it owns in ``target_workspace_id``.

    The caller has checked the session kind, the target workspace and active work,
    and holds each moved session's turn slot (``owned`` names the sessions it holds;
    ``None`` reads them). Runs off the event loop.
    """
    from_workspace_id = session.workspace_id
    moved_at = datetime.now(timezone.utc).isoformat()
    result = MoveResult(session=session, from_workspace_id=from_workspace_id)
    new_root = _workspace_root(app, target_workspace_id)
    owned = owned_sessions(app, session.id) if owned is None else owned
    rows = [row for row in [session, *owned] if needs_move(app, row, target_workspace_id)]
    if not rows:
        return result
    staged: dict[str, list[tuple[Path, Path]]] = {}
    moves: dict[str, dict[str, Any] | None] = {}
    try:
        with ExitStack() as undo:
            for row in rows:
                if row.workspace_id == target_workspace_id:
                    moves[row.id] = None
                    continue
                prior_root = _workspace_root(app, row.workspace_id)
                staged[row.id] = _stage_tool_output(row.id, prior_root, new_root, undo)
                keys = prior_output_keys(app, row)
                if staged[row.id]:
                    keys.add(workspace_key(prior_root))
                moves[row.id] = {
                    "from_workspace_id": row.workspace_id,
                    "to_workspace_id": target_workspace_id,
                    "moved_at": moved_at,
                    "tool_output_keys": sorted(keys),
                    **({} if row.id == session.id else {"with_session_id": session.id}),
                }
            try:
                result.moved = app.state.sessions.move_workspace(target_workspace_id, moves)
            except SessionMoveWriteError as exc:
                if exc.restore_unconfirmed:
                    # Either location may be authoritative after a cold restart.
                    undo.pop_all()
                raise
            undo.pop_all()
    except OSError as exc:
        logger.warning(
            "session move refused reason=%s error=%r", TOOL_OUTPUT_RELOCATE_FAILED_REASON, exc
        )
        raise ToolOutputMoveError from exc
    for row in result.moved:
        if row.id == session.id:
            result.session = row
        try:
            if staged[row.id]:
                _retire_tool_output(staged[row.id])
                result.relocated_tool_output.append(row.id)
        except OSError as exc:
            # Publication succeeded; leave unconfirmed source bytes intact.
            logger.warning(
                "session move source cleanup incomplete reason=%s session=%s error=%r",
                TOOL_OUTPUT_RELOCATE_FAILED_REASON,
                row.id,
                exc,
            )
    trace.event(
        "SESSION",
        "session moved session=%s from=%s to=%s sessions=%d tool_output=%d",
        session.id,
        from_workspace_id,
        target_workspace_id,
        len(result.moved),
        len(result.relocated_tool_output),
    )
    return result
