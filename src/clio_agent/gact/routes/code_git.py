"""Git-native Code surface routes for worktree inspection, diff, revert, land, commit, push, PR."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

from clio_agent.gact import code_git
from clio_agent.gact.acp.locks import run_lock
from clio_agent.gact.acp.turn_ledger import code_meta
from clio_agent.gact.acp.types import AcpError
from clio_agent.gact.off_loop import join_off_loop
from clio_agent.gact.session_auto_title import is_placeholder_title
from clio_agent.gact.session_kind import session_kind
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

_CODE_GIT_STATUS_MAP: dict[str, int] = {
    **dict.fromkeys(("not_a_git_repo", "unknown_remote"), 400),
    **dict.fromkeys(
        "invalid_path invalid_branch invalid_branch_name invalid_worktree_path invalid_base_ref "
        "repo_has_no_commits invalid_message invalid_remote empty_commit_message empty_pr_title "
        "invalid_base_branch unknown_base_branch".split(),
        422,
    ),
    **dict.fromkeys(
        "missing_base_branch workspace_inside_repository uncommitted_changes base_checkout_dirty "
        "base_moved base_checkout_locked unlanded_work nothing_to_commit commit_failed "
        "git_identity_missing worktree_exists worktree_path_exists detached_head mismatched_repo "
        "main_checkout_protected cannot_remove_main_worktree worktree_not_registered "
        "unknown_worktree gh_unavailable code_worktree_missing".split(),
        409,
    ),
    "git_not_found": 503,
}


class RevertFilesRequest(BaseModel):
    paths: list[str] | None = None


class LandBranchRequest(BaseModel):
    strategy: Literal["squash", "auto", "ff_only"] = "squash"
    message: str | None = None
    base_branch: str | None = None


class CommitWorktreeRequest(BaseModel):
    message: str
    paths: list[str] | None = None
    stage_all: bool = True


class PushBranchRequest(BaseModel):
    remote: str = "origin"
    branch: str | None = None
    set_upstream: bool = True


class CreatePullRequestRequest(BaseModel):
    title: str
    body: str = ""
    base: str | None = None
    draft: bool = False
    remote: str = "origin"


def _wire(value: Any, *, exclude: frozenset[str] = frozenset()) -> Any:
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {
            f.name: _wire(getattr(value, f.name)) for f in fields(value) if f.name not in exclude
        }
    if isinstance(value, (list, tuple)):
        return [_wire(item) for item in value]
    return {k: _wire(v) for k, v in value.items()} if isinstance(value, Mapping) else value


def _error_http(
    status_code: int,
    error: str,
    message: str,
    details: dict[str, Any] | None = None,
    *,
    recoverable: bool = True,
) -> HTTPException:
    info = ErrorInfo(error=error, message=message, details=details or {}, recoverable=recoverable)
    return HTTPException(
        status_code=status_code, detail=ErrorEnvelope(error=info).model_dump(exclude_none=True)
    )


_READABLE_GH = {
    "not_installed": "Opening a pull request needs the gh command line tool, which is not installed on the service.",
    "remote_not_hosted": "This branch's remote is not hosted where gh can open a pull request.",
    "not_authenticated": "The gh command line tool is not signed in. Sign in, then try again.",
}
_READABLE_GIT = {
    "push_failed": "The remote refused the push. Technical details has git's reply.",
    "gh_timeout": "Opening the pull request took too long. Try again.",
    "pr_create_failed": "The pull request was not opened. Technical details has the reply.",
    "nothing_to_commit": "There are no changes to commit.",
    "detached_head": "The worktree is not on a branch, so there is nothing to push or land.",
    "base_checkout_dirty": "The base branch's checkout has uncommitted changes, so it cannot move. Commit or stash them there, then land again.",
    "uncommitted_changes": "Commit or revert this thread's changes first.",
}


def _map_code_git_error(exc: code_git.CodeGitError) -> HTTPException:
    code = _CODE_GIT_STATUS_MAP.get(exc.reason, 500)
    details = dict(exc.details or {})
    readable: str | None
    if exc.reason == "unknown_remote":
        remote = details.get("remote") or "origin"
        readable = f"This repository has no remote named {remote}. Add one, then push again."
    elif exc.reason == "gh_unavailable":
        readable = _READABLE_GH.get(str(details.get("cause") or ""))
    else:
        readable = _READABLE_GIT.get(exc.reason)
    if readable and exc.message and exc.message != readable:
        details.setdefault("reply", exc.message)
    return _error_http(code, exc.reason, readable or exc.message, details, recoverable=code < 500)


def _get_code_session(app: FastAPI, sid: str) -> Any:
    if (sess := app.state.sessions.get(sid)) is None:
        raise _error_http(
            404, "not_found", f"session not found: {sid}", {"session_id": sid}, recoverable=False
        )
    if (kind := session_kind(sess)) != "code":
        raise _error_http(
            409,
            "not_a_code_session",
            f"session {sid} is not a code session",
            {"session_id": sid, "session_kind": kind},
        )
    return sess


def _resolve_code_worktree(app: FastAPI, sid: str) -> tuple[Any, dict[str, Any], Path]:
    sess = _get_code_session(app, sid)
    if (getattr(sess, "metadata", None) or {}).get("code_rewind_pending"):
        raise _error_http(409, "checkpoint_recovering", "Wait for checkpoint recovery")
    meta = code_meta(sess)
    if not (wt_raw := str(meta.get("worktree_path") or "").strip()):
        raise _error_http(
            409,
            "missing_worktree",
            f"code session {sid} has no bound worktree_path",
            {"session_id": sid},
        )
    return sess, meta, Path(wt_raw)


async def _mutate(app: FastAPI, sid: str, action: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
    interactive = getattr(app.state, "code_interactive", None)
    if interactive is not None and interactive.is_open(sid):
        msg = f"Close the interactive terminal before you {action}"
        raise _error_http(409, "code_interactive_open", msg, {"session_id": sid, "action": action})
    acp = getattr(app.state, "acp_supervisor", None)
    if acp is not None and acp.is_active(sid):
        msg = f"Wait for the running turn to finish, or stop it, before you {action}"
        raise _error_http(409, "code_turn_running", msg, {"session_id": sid, "action": action})
    try:
        if acp is None:
            return await join_off_loop(fn, *args, **kwargs)
        with run_lock(acp.lock_dir, sid):
            return await join_off_loop(fn, *args, **kwargs)
    except AcpError as exc:
        raise _error_http(409, exc.reason, str(exc)) from exc
    except code_git.CodeGitError as exc:
        raise _map_code_git_error(exc) from exc


async def _run_git_op(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except code_git.CodeGitError as exc:
        raise _map_code_git_error(exc) from exc


def register_code_git_routes(app: FastAPI) -> None:
    """Register ``/v1/code`` git inspection and worktree control routes on ``app``."""

    def base_of(wt: Path, meta: Mapping[str, Any]) -> str | None:
        return code_git.thread_base(
            wt,
            str(meta.get("base_commit") or "").strip() or None,
            str(meta.get("base_branch") or "").strip() or None,
        )

    @app.get("/v1/code/repos/inspect")
    async def inspect_code_repo(path: str = Query(...)) -> dict[str, Any]:
        return _wire(await _run_git_op(code_git.inspect_repo, Path(path)))

    @app.get("/v1/code/sessions/{sid}/git/status")
    async def get_code_git_status(sid: str) -> dict[str, Any]:
        _, meta, wt = _resolve_code_worktree(app, sid)
        base = await _run_git_op(base_of, wt, meta)
        return _wire(await _run_git_op(code_git.worktree_status, wt, base_commit=base))

    @app.get("/v1/code/sessions/{sid}/git/diff")
    async def get_code_git_diff(
        sid: str,
        path: str | None = None,
        against_base: bool = True,
        include_untracked: bool = True,
        max_bytes: int | None = None,
    ) -> dict[str, Any]:
        _, meta, wt = _resolve_code_worktree(app, sid)
        base = await _run_git_op(base_of, wt, meta) if against_base else None
        op = code_git.worktree_diff
        return _wire(
            await _run_git_op(
                op,
                wt,
                base_commit=base,
                path=path,
                include_untracked=include_untracked,
                max_bytes=max_bytes,
            )
        )

    @app.post("/v1/code/sessions/{sid}/git/revert")
    async def post_code_git_revert(sid: str, req: RevertFilesRequest) -> dict[str, Any]:
        _, _, wt = _resolve_code_worktree(app, sid)
        return {
            "worktree_path": str(wt),
            "reverted_files": await _mutate(
                app, sid, "revert", code_git.revert_files, wt, req.paths
            ),
        }

    @app.post("/v1/code/sessions/{sid}/git/land")
    async def post_code_git_land(sid: str, req: LandBranchRequest) -> dict[str, Any]:
        sess, meta, wt = _resolve_code_worktree(app, sid)
        base_branch = (req.base_branch or str(meta.get("base_branch") or "")).strip()
        if not base_branch:
            br, start = str(meta.get("branch") or ""), str(meta.get("base_commit") or "")[:7]
            msg = (
                f"This thread started from a detached commit{f' ({start})' if start else ''}, so there is no branch to land it onto. "
                f"Push it or create a PR, or merge {br or 'its branch'} into a branch of the repository yourself."
            )
            raise _error_http(
                409,
                "missing_base_branch",
                msg,
                {"session_id": sid, "branch": br, "base_commit": meta.get("base_commit")},
            )
        raw_title = str(getattr(sess, "title", "") or "")
        title = "" if is_placeholder_title(raw_title, sid) else raw_title
        res = await _mutate(
            app,
            sid,
            "land",
            code_git.land_branch,
            wt,
            base_branch=base_branch,
            strategy=req.strategy,
            message=req.message,
            title=title,
        )
        if res.landed:
            patch = {"code": {**meta, "base_commit": res.thread_head, "base_branch": base_branch}}
            app.state.sessions.update(sid, metadata_patch=patch)
        return _wire(res, exclude=frozenset({"thread_head"}))

    @app.post("/v1/code/sessions/{sid}/git/commit")
    async def post_code_git_commit(sid: str, req: CommitWorktreeRequest) -> dict[str, Any]:
        _, _, wt = _resolve_code_worktree(app, sid)
        res = await _mutate(
            app,
            sid,
            "commit",
            code_git.commit_worktree,
            wt,
            message=req.message,
            paths=req.paths,
            stage_all=req.stage_all,
        )
        return _wire(res)

    @app.post("/v1/code/sessions/{sid}/git/push")
    async def post_code_git_push(sid: str, req: PushBranchRequest) -> dict[str, Any]:
        _, _, wt = _resolve_code_worktree(app, sid)
        res = await _run_git_op(
            code_git.push_branch,
            wt,
            remote=req.remote,
            branch=req.branch,
            set_upstream=req.set_upstream,
        )
        return _wire(res)

    @app.post("/v1/code/sessions/{sid}/git/pr")
    async def post_code_git_pr(sid: str, req: CreatePullRequestRequest) -> dict[str, Any]:
        _, _, wt = _resolve_code_worktree(app, sid)
        res = await _run_git_op(
            code_git.create_pull_request,
            wt,
            title=req.title,
            body=req.body,
            base=req.base,
            draft=req.draft,
            remote=req.remote,
        )
        return _wire(res)
