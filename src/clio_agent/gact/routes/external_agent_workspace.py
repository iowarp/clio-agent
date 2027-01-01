"""Generic HTTP transport for external-agent workspace/repo/Git launcher capabilities.

All coding-specific Git and worktree semantics live inside the plugin's launcher
(for example ``clio_coder.launcher.CoderLauncher``). This module handles only
request validation, session idle/admission locks, direct-action permission guards,
worktree-existence enforcement, workspace settlement, and typed error mapping.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Query, Request

from clio_agent.gact.external_agents.acp import AcpExternalAgent
from clio_agent.gact.external_agents.manager import (
    EXTERNAL_AGENT_METADATA_KEY,
    ExternalAgentManager,
)
from clio_agent.gact.external_agents.types import ExternalAgentError
from clio_agent.gact.off_loop import join_cleanup, join_off_loop
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.routes.workspace_file_scope import resolve_external_agent_worktree_root
from clio_agent.gact.turn_runner import TurnAdmissionError
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps

HTTP_STATUS_BY_REASON: dict[str, int] = {
    "not_a_git_repo": 400,
    "unknown_remote": 400,
    "external_agent_not_found": 404,
    "session_not_found": 404,
    "workspace_not_found": 404,
    "path_not_found": 404,
    "session_busy": 409,
    "rewind_recovery_required": 409,
    "code_worktree_missing": 409,
    "missing_base_branch": 409,
    "uncommitted_changes": 409,
    "base_checkout_dirty": 409,
    "base_moved": 409,
    "land_base_changed": 409,
    "nothing_to_commit": 409,
    "commit_failed": 409,
    "git_identity_missing": 409,
    "detached_head": 409,
    "worktree_not_owned": 409,
    "worktree_binding_changed": 409,
    "gh_unavailable": 409,
    "gh_timeout": 409,
    "push_failed": 409,
    "pr_create_failed": 409,
    "revert_failed": 409,
    "invalid_request": 422,
    "confirmation_required": 422,
    "invalid_setting_value": 422,
    "setting_not_found": 422,
    "session_not_external": 422,
    "invalid_path": 422,
    "invalid_branch_name": 422,
    "invalid_base_ref": 422,
    "invalid_base_branch": 422,
    "unknown_base_branch": 422,
    "invalid_land_strategy": 422,
    "invalid_remote": 422,
    "empty_commit_message": 422,
    "empty_pr_title": 422,
    "cwd_missing": 422,
    "workspace_required": 422,
    "workspace_ops_unsupported": 501,
    "git_not_found": 503,
    "external_agent_unavailable": 503,
    "external_agent_plugin_changed": 503,
    "plugin_store_unavailable": 503,
    "server_shutting_down": 503,
    "script_peers_not_allowed": 403,
    "peers_locked": 403,
    "peer_id_taken": 409,
    "peer_ambiguous": 409,
    "peer_not_removable": 409,
    "peer_field_not_editable": 422,
    "peer_card_invalid": 422,
    "peer_auth_requires_https": 422,
    "peer_token_invalid": 422,
    "peer_token_needed": 422,
    "peer_token_unsaved": 503,
    "peers_unwritable": 503,
}


def http_error(exc: ExternalAgentError) -> HTTPException:
    """Convert an ``ExternalAgentError`` into a typed ``ErrorEnvelope`` HTTPException."""
    status = HTTP_STATUS_BY_REASON.get(exc.reason, 503)
    return HTTPException(
        status_code=status,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error=exc.reason,
                message=str(exc),
                details=exc.details,
                recoverable=status < 500,
            )
        ).model_dump(exclude_none=True),
    )


def _launcher_error(exc: Exception, fallback_reason: str) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, ExternalAgentError):
        return http_error(exc)
    reason = str(getattr(exc, "reason", "") or fallback_reason)
    raw_details = getattr(exc, "details", None)
    details = dict(raw_details) if isinstance(raw_details, Mapping) else {}
    return http_error(ExternalAgentError(str(exc), reason=reason, **details))


def _accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return name in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def _parse_paths(raw: Any) -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise http_error(
            ExternalAgentError("paths must be a list of file paths", reason="invalid_path")
        )
    return list(raw)


def register_external_agent_workspace_routes(
    app: FastAPI,
    deps: "GactDeps",
    get_manager: Callable[[FastAPI], ExternalAgentManager],
) -> None:
    """Register pre-session repo inspection and session-bound Git workspace routes."""

    def _agent_launcher_op(agent_id: str, op_name: str) -> Any:
        mgr = get_manager(app)
        try:
            agent_inst = mgr.get_agent(agent_id)
            launcher = (
                agent_inst._get_launcher() if isinstance(agent_inst, AcpExternalAgent) else None
            )
        except ExternalAgentError as exc:
            raise http_error(exc) from exc
        fn = getattr(launcher, op_name, None)
        if not callable(fn):
            raise http_error(
                ExternalAgentError(
                    f"External agent {agent_id!r} does not expose {op_name}",
                    reason="workspace_ops_unsupported",
                )
            )
        return fn

    def _session_launcher_op(sid: str, op_name: str) -> tuple[dict[str, Any], Any]:
        if app.state.sessions.get(sid) is None:
            raise http_error(
                ExternalAgentError(f"Session {sid!r} not found", reason="session_not_found")
            )
        mgr = get_manager(app)
        binding = mgr.session_binding(sid)
        if binding is None:
            raise http_error(
                ExternalAgentError(
                    f"Session {sid!r} is not bound to an external agent",
                    reason="session_not_external",
                    session_id=sid,
                )
            )
        try:
            agent_inst = mgr.session_agent(sid, binding)
            if (
                binding.get("plugin_id")
                and binding["plugin_id"] != agent_inst.declaration.plugin_id
            ):
                raise ExternalAgentError(
                    "The owning plugin changed", reason="external_agent_plugin_changed"
                )
            launcher = (
                agent_inst._get_launcher() if isinstance(agent_inst, AcpExternalAgent) else None
            )
        except ExternalAgentError as exc:
            raise http_error(exc) from exc
        fn = getattr(launcher, op_name, None)
        if not callable(fn):
            raise http_error(
                ExternalAgentError(
                    f"External agent {binding['id']!r} does not expose {op_name}",
                    reason="workspace_ops_unsupported",
                )
            )
        return binding, fn

    def _require_idle_session(sid: str, binding: Mapping[str, Any]) -> Any:
        session = app.state.sessions.get(sid)
        if session is None:
            raise http_error(
                ExternalAgentError(f"Session {sid!r} not found", reason="session_not_found")
            )
        if binding.get("pending_rewind"):
            raise http_error(
                ExternalAgentError(
                    "Session is recovering from a checkpoint rewind",
                    reason="rewind_recovery_required",
                )
            )
        if session.status in {"running", "stopping", "waiting_permission", "waiting_user"}:
            raise TurnAdmissionError(sid)
        return session

    async def _run_idle_mutation(
        sid: str,
        busy_message: str,
        action: Callable[[], Any],
    ) -> dict[str, Any]:
        runner = app.state.turn_runner
        await runner.settle_admission(sid)
        try:
            with runner.session_change(sid):
                return await action()
        except TurnAdmissionError as exc:
            raise http_error(ExternalAgentError(busy_message, reason="session_busy")) from exc

    async def _settle(
        sid: str, binding: Mapping[str, Any], *, read_only_poll: bool = False
    ) -> None:
        if not binding.get("worktree_path") or not binding.get("repo_root"):
            return
        mgr = get_manager(app)
        agent = mgr.session_agent(sid, binding)
        if read_only_poll:
            await mgr.settle_workspace(agent, binding, read_only_poll=True)
            return
        await join_cleanup(mgr.settle_workspace(agent, binding))

    def _require_reads_open() -> ExternalAgentManager:
        mgr = get_manager(app)
        try:
            mgr.require_workspace_reads_open()
        except ExternalAgentError as exc:
            raise http_error(exc) from exc
        return mgr

    @app.get("/v1/external-agents/{agent_id}/repo")
    async def inspect_external_agent_repo(
        agent_id: str,
        path: str = "",
        workspace_id: str = "",
    ) -> dict[str, Any]:
        mgr = _require_reads_open()
        inspect_fn = _agent_launcher_op(agent_id, "inspect_repo")
        target = path.strip()
        if not target and workspace_id.strip():
            ws = app.state.workspaces.get(workspace_id.strip())
            if ws is None:
                raise http_error(
                    ExternalAgentError(
                        f"Workspace {workspace_id.strip()!r} not found",
                        reason="workspace_not_found",
                        workspace_id=workspace_id.strip(),
                    )
                )
            target = str(getattr(ws, "root_path", "") or "").strip()
        if not target:
            raise http_error(
                ExternalAgentError(
                    "Either path or workspace_id is required",
                    reason="invalid_request",
                )
            )
        try:
            if _accepts_kwarg(inspect_fn, "allow_non_git"):
                return dict(
                    await mgr.run_read_only_workspace_op(
                        inspect_fn,
                        target,
                        allow_non_git=True,
                        name=f"external-agent-repo:{agent_id}",
                    )
                )
            return dict(
                await mgr.run_read_only_workspace_op(
                    inspect_fn,
                    target,
                    name=f"external-agent-repo:{agent_id}",
                )
            )
        except Exception as exc:  # noqa: BLE001
            raise _launcher_error(exc, "not_a_git_repo") from exc

    @app.get("/v1/sessions/{sid}/external-agent/repo")
    async def inspect_session_external_agent_repo(sid: str) -> dict[str, Any]:
        mgr = _require_reads_open()
        binding, inspect_fn = _session_launcher_op(sid, "inspect_repo")
        target = str(binding.get("repo_root") or binding.get("cwd") or "").strip()
        if not target:
            raise http_error(
                ExternalAgentError("Session has no working directory", reason="cwd_missing")
            )
        try:
            if _accepts_kwarg(inspect_fn, "allow_non_git"):
                return dict(
                    await mgr.run_read_only_workspace_op(
                        inspect_fn,
                        target,
                        allow_non_git=True,
                        name=f"external-agent-session-repo:{sid}",
                    )
                )
            return dict(
                await mgr.run_read_only_workspace_op(
                    inspect_fn,
                    target,
                    name=f"external-agent-session-repo:{sid}",
                )
            )
        except Exception as exc:  # noqa: BLE001
            raise _launcher_error(exc, "not_a_git_repo") from exc

    @app.get("/v1/sessions/{sid}/external-agent/git/status")
    async def get_session_external_agent_git_status(
        sid: str,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        mgr = _require_reads_open()
        binding, status_fn = _session_launcher_op(sid, "worktree_status")
        wt = str(resolve_external_agent_worktree_root(app, sid, binding))
        base_commit = str(binding.get("base_commit") or "").strip() or None
        base_branch = str(binding.get("base_branch") or "").strip() or None
        repo_root = str(binding.get("repo_root") or "").strip() or None
        try:
            await _settle(sid, binding, read_only_poll=True)
            payload = dict(
                await mgr.run_read_only_workspace_op(
                    status_fn,
                    wt,
                    base_commit=base_commit,
                    base_branch=base_branch,
                    repo_root=repo_root,
                    limit=limit,
                    name=f"external-agent-git-status:{sid}",
                )
            )
        except Exception as exc:  # noqa: BLE001
            raise _launcher_error(exc, "git_status_failed") from exc
        if base_branch and not payload.get("base_branch"):
            payload["base_branch"] = base_branch
        return payload

    @app.get("/v1/sessions/{sid}/external-agent/diff")
    async def get_session_external_agent_diff(
        sid: str,
        path: str | None = None,
        against_base: bool = True,
        include_untracked: bool = True,
        max_bytes: int = Query(default=512_000, ge=1024, le=5_000_000),
    ) -> dict[str, Any]:
        mgr = _require_reads_open()
        binding, diff_fn = _session_launcher_op(sid, "worktree_diff")
        wt = str(resolve_external_agent_worktree_root(app, sid, binding))
        base_commit = str(binding.get("base_commit") or "").strip() or None
        base_branch = str(binding.get("base_branch") or "").strip() or None
        repo_root = str(binding.get("repo_root") or "").strip() or None
        kwargs: dict[str, Any] = {"base_commit": base_commit}
        if _accepts_kwarg(diff_fn, "base_branch"):
            kwargs["base_branch"] = base_branch
        if _accepts_kwarg(diff_fn, "repo_root"):
            kwargs["repo_root"] = repo_root
        if _accepts_kwarg(diff_fn, "path") and path is not None:
            kwargs["path"] = path
        if _accepts_kwarg(diff_fn, "against_base"):
            kwargs["against_base"] = against_base
        if _accepts_kwarg(diff_fn, "include_untracked"):
            kwargs["include_untracked"] = include_untracked
        if _accepts_kwarg(diff_fn, "max_bytes"):
            kwargs["max_bytes"] = max_bytes
        try:
            await _settle(sid, binding, read_only_poll=True)
            payload = dict(
                await mgr.run_read_only_workspace_op(
                    diff_fn,
                    wt,
                    name=f"external-agent-diff:{sid}",
                    **kwargs,
                )
            )
        except Exception as exc:  # noqa: BLE001
            raise _launcher_error(exc, "git_diff_failed") from exc
        if base_branch and not payload.get("base_branch"):
            payload["base_branch"] = base_branch
        return payload

    @app.post("/v1/sessions/{sid}/external-agent/git/commit")
    async def commit_session_external_agent_worktree(sid: str, request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/sessions/{sid}/external-agent/git/commit")

        async def _do_commit() -> dict[str, Any]:
            binding, commit_fn = _session_launcher_op(sid, "commit_worktree")
            session = _require_idle_session(sid, binding)
            wt = str(resolve_external_agent_worktree_root(app, sid, binding))
            message = str(body.get("message") or "").strip()
            if not message:
                raise http_error(
                    ExternalAgentError("Commit message is required", reason="empty_commit_message")
                )
            paths = _parse_paths(body.get("paths"))
            stage_all = bool(body.get("stage_all", True))
            deps.guard_direct_destructive_action(
                app,
                session_id=sid,
                workspace_id=session.workspace_id,
                tool_name="gact.external_agent.commit",
                args={"session_id": sid, "paths": paths, "stage_all": stage_all},
                summary=f"commit changes on {binding.get('branch') or 'worktree'}",
                reason="user_requested_worktree_commit",
            )
            try:
                await _settle(sid, binding)
                return dict(
                    await join_off_loop(
                        commit_fn,
                        wt,
                        message=message,
                        paths=paths,
                        stage_all=stage_all,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                raise _launcher_error(exc, "commit_failed") from exc

        return await _run_idle_mutation(sid, "Committing requires an idle session", _do_commit)

    @app.post("/v1/sessions/{sid}/external-agent/git/revert")
    async def revert_session_external_agent_files(sid: str, request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/sessions/{sid}/external-agent/git/revert")
        if body.get("confirmed") is not True:
            raise http_error(
                ExternalAgentError(
                    "Explicit confirmation (confirmed: true) is required to revert files",
                    reason="confirmation_required",
                )
            )

        async def _do_revert() -> dict[str, Any]:
            binding, revert_fn = _session_launcher_op(sid, "revert_files")
            session = _require_idle_session(sid, binding)
            wt = str(resolve_external_agent_worktree_root(app, sid, binding))
            paths = _parse_paths(body.get("paths"))
            include_untracked = bool(body.get("include_untracked", False))
            deps.guard_direct_destructive_action(
                app,
                session_id=sid,
                workspace_id=session.workspace_id,
                tool_name="gact.external_agent.revert",
                args={
                    "session_id": sid,
                    "paths": paths,
                    "include_untracked": include_untracked,
                },
                summary=(
                    f"revert {len(paths)} file(s)"
                    if paths is not None
                    else "revert all uncommitted changes"
                ),
                reason="user_requested_worktree_revert",
            )
            try:
                await _settle(sid, binding)
                return dict(
                    await join_off_loop(
                        revert_fn,
                        wt,
                        paths=paths,
                        include_untracked=include_untracked,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                raise _launcher_error(exc, "revert_failed") from exc

        return await _run_idle_mutation(sid, "Reverting requires an idle session", _do_revert)

    @app.post("/v1/sessions/{sid}/external-agent/git/push")
    async def push_session_external_agent_branch(sid: str, request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/sessions/{sid}/external-agent/git/push")

        async def _do_push() -> dict[str, Any]:
            binding, push_fn = _session_launcher_op(sid, "push_branch")
            session = _require_idle_session(sid, binding)
            wt = str(resolve_external_agent_worktree_root(app, sid, binding))
            remote = str(body.get("remote") or "origin").strip() or "origin"
            branch = str(body.get("branch") or "").strip() or None
            set_upstream = bool(body.get("set_upstream", True))
            deps.guard_direct_destructive_action(
                app,
                session_id=sid,
                workspace_id=session.workspace_id,
                tool_name="gact.external_agent.push",
                args={
                    "session_id": sid,
                    "remote": remote,
                    "branch": branch or binding.get("branch"),
                },
                summary=f"push {branch or binding.get('branch') or 'branch'} to {remote}",
                reason="user_requested_branch_push",
            )
            try:
                await _settle(sid, binding)
                return dict(
                    await join_off_loop(
                        push_fn,
                        wt,
                        remote=remote,
                        branch=branch,
                        set_upstream=set_upstream,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                raise _launcher_error(exc, "push_failed") from exc

        return await _run_idle_mutation(sid, "Pushing requires an idle session", _do_push)

    @app.post("/v1/sessions/{sid}/external-agent/git/pr")
    async def create_session_external_agent_pr(sid: str, request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/sessions/{sid}/external-agent/git/pr")

        async def _do_pr() -> dict[str, Any]:
            binding, pr_fn = _session_launcher_op(sid, "create_pull_request")
            session = _require_idle_session(sid, binding)
            wt = str(resolve_external_agent_worktree_root(app, sid, binding))
            title = str(body.get("title") or "").strip()
            if not title:
                raise http_error(
                    ExternalAgentError("Pull request title is required", reason="empty_pr_title")
                )
            pr_body = str(body.get("body") or "")
            base = str(body.get("base") or binding.get("base_branch") or "").strip() or None
            draft = bool(body.get("draft", False))
            remote = str(body.get("remote") or "origin").strip() or "origin"
            deps.guard_direct_destructive_action(
                app,
                session_id=sid,
                workspace_id=session.workspace_id,
                tool_name="gact.external_agent.pr",
                args={"session_id": sid, "remote": remote, "base": base, "draft": draft},
                summary=f"create pull request for {binding.get('branch') or 'branch'}",
                reason="user_requested_pull_request",
            )
            try:
                await _settle(sid, binding)
                return dict(
                    await join_off_loop(
                        pr_fn,
                        wt,
                        title=title,
                        body=pr_body,
                        base=base,
                        draft=draft,
                        remote=remote,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                raise _launcher_error(exc, "pr_create_failed") from exc

        return await _run_idle_mutation(
            sid, "Creating a pull request requires an idle session", _do_pr
        )

    @app.post("/v1/sessions/{sid}/external-agent/land")
    async def land_session_external_agent_branch(sid: str, request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/sessions/{sid}/external-agent/land")

        async def _do_land() -> dict[str, Any]:
            binding, land_fn = _session_launcher_op(sid, "land_branch")
            session = _require_idle_session(sid, binding)
            wt = str(resolve_external_agent_worktree_root(app, sid, binding))
            base_branch = str(
                body.get("base_branch")
                or body.get("target_branch")
                or binding.get("base_branch")
                or ""
            ).strip()
            if not base_branch:
                raise http_error(
                    ExternalAgentError("base_branch is required", reason="invalid_request")
                )
            strategy = str(body.get("strategy") or "squash").strip()
            message = str(body.get("message") or "").strip() or None
            title = str(body.get("title") or session.title).strip()
            deps.guard_direct_destructive_action(
                app,
                session_id=sid,
                workspace_id=session.workspace_id,
                tool_name="gact.external_agent.land",
                args={"session_id": sid, "base_branch": base_branch, "strategy": strategy},
                summary=f"land {binding.get('branch')} on {base_branch}",
                reason="user_requested_branch_landing",
            )
            try:
                await _settle(sid, binding)
                result = dict(
                    await join_off_loop(
                        land_fn,
                        wt,
                        base_branch=base_branch,
                        strategy=strategy,
                        message=message,
                        title=title,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                raise _launcher_error(exc, "land_failed") from exc
            result.setdefault("source_branch", str(binding.get("branch") or ""))
            result.setdefault("target_branch", base_branch)
            result.setdefault("strategy", strategy)
            result.setdefault("commit_sha", str(result.get("commit") or ""))
            if result.get("landed"):
                thread_head = str(result.get("thread_head") or "").strip()
                updated_binding = dict(binding)
                updated_binding["base_branch"] = base_branch
                if thread_head:
                    updated_binding["base_commit"] = thread_head
                app.state.sessions.update(
                    sid, metadata_patch={EXTERNAL_AGENT_METADATA_KEY: updated_binding}
                )
            return result

        return await _run_idle_mutation(sid, "Landing requires an idle session", _do_land)
