"""Set up the Code session an ACP task runs in: its repository, worktree and model."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from clio_agent.gact import code_git
from clio_agent.gact.acp.types import AcpError
from clio_agent.gact.acp.worker import resolve_instance_home
from clio_agent.gact.fleet.child_model import caller_model, fleet_entries, warm_model_catalog
from clio_agent.gact.fleet.selection import choose_model
from clio_agent.sdk.model import Requires

logger = logging.getLogger(__name__)


def thread_branch(requested: str) -> str:
    branch, leaf = (
        code_git.new_thread_branch(),
        "-".join(p for p in requested.strip().split("/") if p),
    )
    return f"{branch.rsplit('/', 1)[0]}/{leaf}" if leaf else branch


def checkout_changes(git: Mapping[str, Any]) -> list[str]:
    repo, work = str(git.get("repo_root") or ""), str(git.get("worktree_path") or "")
    if not repo or not work or Path(repo).resolve() == Path(work).resolve():
        return []
    try:
        return [f.path for f in code_git.worktree_status(Path(repo)).files if not f.untracked]
    except code_git.CodeGitError as exc:
        logger.warning("acp_checkout_status_unavailable repo=%s reason=%s", repo, exc.reason)
        return []


def _workspace_folders(app: Any, wid: str) -> list[Path]:
    from clio_agent.gact.runtime.grants import GRANTED_ROOTS_CONFIG_KEY  # noqa: PLC0415

    if (ws := app.state.workspaces.get(wid)) is None:
        return []
    granted = (getattr(ws, "config", None) or {}).get(GRANTED_ROOTS_CONFIG_KEY) or []
    return [
        Path(f).resolve()
        for f in [str(getattr(ws, "root_path", "") or ""), *map(str, granted)]
        if f
    ]


def _unheld_workspace_folder(app: Any, wid: str, path: Path) -> bool:
    path = path.resolve()
    if not path.is_dir() or not any(path.is_relative_to(f) for f in _workspace_folders(app, wid)):
        return False
    try:
        code_git.resolve_repo_root(path)
    except code_git.CodeGitError as exc:
        return exc.reason == "not_a_git_repo"
    return False


async def approve_repository(app: Any, sid: str, wid: str, repo_path: str) -> None:
    def check() -> None:
        if _unheld_workspace_folder(app, wid, Path(repo_path)):
            return
        root = code_git.resolve_repo_root(Path(repo_path)).resolve()
        if any(root.is_relative_to(f) for f in _workspace_folders(app, wid)):
            return
        from clio_agent.gact.folder_access import request_folder_access  # noqa: PLC0415

        why = f"A coding session would branch and work on the git repository {root}, outside this workspace's folders."
        sess = app.state.sessions.get(sid)
        decision = request_folder_access(
            app,
            sid,
            sess,
            "spawn_agent_task",
            {"path": str(root), "access_reason": why},
            [str(root)],
        )
        if decision == "allow" and any(
            root.is_relative_to(f) for f in _workspace_folders(app, wid)
        ):
            return
        said = getattr(decision, "deny_message", "") or "The folder was not granted."
        raise AcpError(
            f"The person did not approve a coding session on {root}. {said}",
            reason="repository_not_approved",
        )

    await asyncio.to_thread(check)


async def bind_thread(
    app: Any,
    wid: str,
    repo_path: str,
    create: bool = True,
    branch_name: str = "",
    base_ref: str | None = None,
    *,
    prefix_branch: bool = True,
    allow_unheld: bool = True,
) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        rp = repo_path.strip()
        ws = (
            ws_store.get(wid)
            if not rp and (ws_store := getattr(app.state, "workspaces", None)) is not None
            else None
        )
        folder = str(getattr(ws, "root_path", "") or "").strip()
        if not rp and not folder:
            msg = "Choose a repository: this workspace has no folder for the thread to work in"
            raise AcpError(msg, reason="code_session_unbound", workspace_id=wid)
        if folder and not Path(folder).is_dir():
            raise AcpError(
                f"The workspace folder does not exist: {folder}",
                reason="workspace_folder_missing",
                workspace_id=wid,
                folder=folder,
            )
        if allow_unheld and rp and _unheld_workspace_folder(app, wid, Path(rp)):
            return code_git.bind_folder(Path(rp))
        branch = (
            thread_branch(branch_name)
            if prefix_branch
            else (branch_name.strip() or code_git.new_thread_branch())
        )
        binder = code_git.bind_repository if rp else code_git.bind_workspace_folder
        wt_dir = resolve_instance_home(app, None) / "code-worktrees"
        return binder(
            Path(rp or folder), wt_dir, create=create, branch_name=branch, base_ref=base_ref
        )

    return await asyncio.to_thread(run)


async def proxy_model(
    app: Any, caller_sess: Any, model: str
) -> tuple[dict[str, str], dict[str, Any]]:
    if model:
        await warm_model_catalog(app)
    choice = choose_model(
        fleet_entries(app, needed=bool(model)),
        explicit=model,
        prefers_chain=[],
        requires=Requires(),
        attribution={},
        inherited=caller_model(app, caller_sess),
    )
    ran = dict(choice.ran)
    provider_id = str(ran.get("provider_id") or "").strip()
    if not provider_id:
        from clio_agent.gact.acp.engines import resolve_acp_model_route  # noqa: PLC0415

        provider_id, _ = resolve_acp_model_route(app, caller_sess, auth_mode="native")
    if provider_id and provider_id != "unknown":
        from clio_agent.providers.http_wire import WireRouteError, wire_protocol  # noqa: PLC0415

        try:
            wire_protocol(provider_id)
        except WireRouteError as exc:
            raise AcpError(
                str(exc), reason=exc.reason, details={"provider_id": provider_id}
            ) from exc
    return ran, choice.to_dict()
