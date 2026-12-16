"""Changes to a repository's files belong to Code, not to the agent's file tools.

With the Code engine installed, an Agent conversation (and every child it spawns) that
asks ``fs_write_file`` or ``fs_edit_file`` to change a file a git repository tracks, or to
create a file in its work tree, or asks ``fs_git_commit`` to commit in an existing
repository, is refused with the typed reason :data:`REASON_REPOSITORY_OWNED_BY_CODE`. The
refusal names the repository so the model can hand the change to an ``acp`` child, which
makes it in a worktree on its own branch. Paths the repository ignores stay writable to the
file tools, and so does everything outside a repository (the session's scratch folder among
them). The same sessions' shells write nowhere inside a repository: :func:`owns_repositories`
is bound per call (:mod:`clio_agent.tools.write_scope`) and the shell's fence drops those
roots. Code sessions, and a CLIO without the Code engine, keep the ordinary gate: there is
no Code session to hand the change to.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact.acp.engines import code_engine_ready
from clio_agent.gact.code_git import CodeGitError
from clio_agent.gact.code_git.worktrees import _run_git, resolve_repo_root
from clio_agent.gact.session_kind import session_kind
from clio_agent.tools.execution import get_active_tool_workspace_root
from clio_agent.tools.fs_edit import FILE_WRITE_TOOLS
from clio_agent.tools.write_scope import code_owns_repositories

if TYPE_CHECKING:
    from fastapi import FastAPI

REASON_REPOSITORY_OWNED_BY_CODE = "repository_owned_by_code"


def owning_repository(raw_path: str, base: str | None) -> tuple[Path, bool] | None:
    """The repository whose work tree ``raw_path`` is in, and whether it tracks the file.

    ``None`` when the path is outside every repository or the repository ignores it.
    """
    path = Path(raw_path).expanduser()
    if not path.is_absolute() and base:
        path = Path(base) / path
    if path.is_dir():
        return None
    path = path.resolve()
    folder = path.parent
    while not folder.is_dir():
        if folder.parent == folder:
            return None
        folder = folder.parent
    try:
        root = resolve_repo_root(folder)
    except CodeGitError:
        return None  # not inside a repository: nothing for Code to own
    if path.is_file():
        rc, _, _ = _run_git(root, ["ls-files", "--error-unmatch", "--", str(path)])
        if rc == 0:
            return root, True
    rc, _, _ = _run_git(root, ["check-ignore", "-q", "--", str(path)])
    return None if rc == 0 else (root, False)


def owns_repositories(session: Any) -> bool:
    """Whether ``session``'s writes leave every git repository to Code."""
    return session_kind(session) != "code" and code_engine_ready()


def _repository_at(raw_path: str, base: str | None) -> Path | None:
    folder = Path(raw_path).expanduser()
    folder = folder if folder.is_absolute() or not base else Path(base) / folder
    try:
        return resolve_repo_root(folder) if folder.is_dir() else None
    except CodeGitError:
        return None  # fs_git_commit init makes a new repository there: not Code's


def guard_repository_writes(app: FastAPI, gate: Callable[..., str]) -> Callable[..., str]:
    """Wrap a permission gate so repository files are refused before it asks."""

    def guarded(
        name: str, args: Mapping[str, Any], context: Mapping[str, Any] | None = None
    ) -> str:
        path = args.get("path")
        base = get_active_tool_workspace_root()
        owner = None
        if code_owns_repositories() and isinstance(path, str) and path:
            if name in FILE_WRITE_TOOLS and (found := owning_repository(path, base)):
                where = "is tracked by" if found[1] else "would be a new file in"
                owner = found[0], f"{path} {where}"
            elif name == "fs_git_commit" and (root := _repository_at(path, base)):
                owner = root, f"Committing {path} changes"
        return (_deny(app, name, args, *owner) if owner is not None else "") or gate(
            name, args, context
        )

    return guarded


def _deny(app: FastAPI, name: str, args: Mapping[str, Any], root: Path, what: str) -> str:
    from clio_agent.gact.permission_delivery import record_resolved_permission  # noqa: PLC0415
    from clio_agent.gact.permission_gate import DenyDecision  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _resolve_tool_session  # noqa: PLC0415

    sid, _session = _resolve_tool_session(app)
    message = (
        f"{what} the git repository {root}. Changes to a repository's files are made in a "
        "Code session: hand this change to spawn_agent_task with agent acp (code.repo_path "
        "names the repository), with the goal, the files and the constraints."
    )
    record_resolved_permission(
        app,
        session_id=sid,
        tool_name=name,
        args=args,
        status="auto_denied",
        action="deny",
        summary=f"{name!r} refused: {root} is a repository, its changes are made in Code",
        reason=REASON_REPOSITORY_OWNED_BY_CODE,
    )
    return DenyDecision(message, "Code makes repository changes")
