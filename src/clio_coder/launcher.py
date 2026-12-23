"""``FxCoderLauncher`` — dynamically loaded by CLIO's ACP client when the coding plugin is installed.

Implements the duck-typed launcher contract (``check_availability``,
``prepare_launch``, ``map_path_to_agent``, ``map_path_from_agent``,
``cleanup_session``) plus optional Git workspace/diff/land helpers, so CLIO core
never imports ``clio_coder`` directly.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from clio_coder import git_ops
from clio_coder.fx_home import PROXY_TOKEN_ENV, prepare_fx_home, remove_fx_home
from clio_coder.fx_packaging import (
    FX_RELEASE_VERSION,
    detect_platform_key,
    resolve_fx_binary,
)
from clio_coder.types import CoderError, LandStrategy
from clio_coder.wsl import (
    build_wsl_confined_argv,
    configured_wsl_distro,
    probe_wsl_fx,
    remove_wsl_session_home,
    windows_to_wsl_path,
    wsl_executable,
    wsl_git_version,
    wsl_session_home_paths,
    wsl_to_windows_path,
)


class FxCoderLauncher:
    """Native (Linux/macOS) and interim WSL2 (Windows) launcher for ``clio-coder`` on ``fx``."""

    def __init__(self, *, wsl_distro: str = "") -> None:
        self._explicit_distro = wsl_distro.strip()

    def _is_windows(self) -> bool:
        return sys.platform == "win32"

    def _local_fx_override(self) -> Path | None:
        env_bin = os.environ.get("CLIO_FX_BIN", "").strip()
        if not env_bin:
            return None
        override = Path(env_bin).expanduser()
        return override if override.is_file() else None

    def check_availability(self) -> dict[str, Any]:
        """Return availability and concise hover reason for the Plugins UI."""
        if self._is_windows():
            override = self._local_fx_override()
            if override is not None:
                return {
                    "available": True,
                    "reason": "",
                    "message": "",
                    "fix": "",
                    "route": "local",
                    "details": {"route": "local", "binary": str(override)},
                }
            probe = probe_wsl_fx(self._explicit_distro)
            if probe.available:
                return {
                    "available": True,
                    "reason": "",
                    "message": "",
                    "fix": "",
                    "route": "wsl2",
                    "details": {
                        "route": probe.route,
                        "distro": probe.distro,
                        "binary": probe.binary,
                        "version": probe.version,
                        "fence": probe.fence,
                    },
                }
            return {
                "available": False,
                "reason": probe.reason or "wsl_unavailable",
                "message": probe.message or "Needs WSL",
                "fix": probe.fix,
                "route": "unavailable",
                "details": {
                    "distro": probe.distro,
                    "detail": probe.detail,
                },
            }

        binary, source = resolve_fx_binary()
        if binary is not None:
            return {
                "available": True,
                "reason": "",
                "message": "",
                "fix": "",
                "route": "local",
                "details": {"route": "local", "binary": str(binary), "source": source},
            }
        key = detect_platform_key() or sys.platform
        return {
            "available": False,
            "reason": "fx_binary_missing",
            "message": f"Needs pinned fx v{FX_RELEASE_VERSION}",
            "fix": f'"{sys.executable}" -m clio_coder.fx_packaging',
            "route": "unavailable",
            "details": {"platform": key, "detail": source},
        }

    def map_path_to_agent(
        self,
        host_path: str,
        *,
        route: str = "",
        distro: str = "",
    ) -> str:
        if not host_path or not self._is_windows():
            return host_path
        effective_route = route.strip().lower()
        if effective_route == "local" or (
            not effective_route and self._local_fx_override() is not None
        ):
            return host_path
        resolved_distro = distro.strip() or configured_wsl_distro(self._explicit_distro)
        return windows_to_wsl_path(host_path, resolved_distro)

    def map_path_from_agent(
        self,
        agent_path: str,
        *,
        route: str = "",
        distro: str = "",
    ) -> str:
        if not agent_path or not self._is_windows():
            return agent_path
        effective_route = route.strip().lower()
        if effective_route == "local" or (
            not effective_route and self._local_fx_override() is not None
        ):
            return agent_path
        resolved_distro = distro.strip() or configured_wsl_distro(self._explicit_distro)
        return wsl_to_windows_path(agent_path, resolved_distro)

    def cleanup_session(
        self,
        session_id: str,
        *,
        instance_home: str,
        route: str = "",
        distro: str = "",
    ) -> None:
        if instance_home:
            home = Path(instance_home) / "fx-home"
            if home.exists():
                shutil.rmtree(home, ignore_errors=True)
        remove_fx_home(session_id)
        if self._is_windows():
            resolved_distro = distro.strip() or configured_wsl_distro(self._explicit_distro)
            if resolved_distro and (route.strip().lower() == "wsl2" or distro.strip()):
                remove_wsl_session_home(resolved_distro, session_id)

    def prepare_launch(
        self,
        *,
        session_id: str,
        cwd: str,
        instance_home: str,
        proxy_url: str | None = None,
        proxy_token: str | None = None,
        proxy_token_env: str = PROXY_TOKEN_ENV,
        model_id: str = "",
        protocol: str = "openai-chat-completions",
        model_metadata: Mapping[str, Any] | None = None,
        mcp_servers: Sequence[Mapping[str, Any]] = (),
        extra_env: Mapping[str, str] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Prepare ``FX_HOME`` and return a launch-plan dict for CLIO's ACP client."""
        if not proxy_url or not proxy_token:
            raise CoderError(
                "clio-coder requires CLIO's loopback model proxy (url + token)",
                reason="model_proxy_missing",
            )
        resolved_model = model_id.strip() or "default"
        persisted_distro = (
            str(metadata.get("wsl_distro") or metadata.get("distro") or "").strip()
            if isinstance(metadata, Mapping)
            else ""
        )
        git_meta_roots = tuple(
            str(p) for p in (git_ops.worktree_git_write_roots(cwd) if cwd else ())
        )

        if self._is_windows():
            override = self._local_fx_override()
            if override is not None:
                home_override = (Path(instance_home) / "fx-home") if instance_home else None
                _fx_home, fx_env = prepare_fx_home(
                    session_id,
                    proxy_url=proxy_url,
                    proxy_token=proxy_token,
                    proxy_token_env=proxy_token_env,
                    model_id=resolved_model,
                    protocol=protocol,
                    model_metadata=model_metadata,
                    home_override=home_override,
                )
                env = {**os.environ, **(dict(extra_env) if extra_env else {}), **fx_env}
                return {
                    "argv": (str(override), "acp"),
                    "cwd": cwd,
                    "agent_cwd": cwd,
                    "env": env,
                    "route": "local",
                    "extra_write_roots": git_meta_roots,
                    "mcp_servers": tuple(dict(row) for row in mcp_servers),
                    "metadata": {
                        "session_meta": {"_meta": {"fx": {"hooks": {"captureContent": False}}}},
                    },
                }
            return self._prepare_windows_wsl_launch(
                session_id=session_id,
                cwd=cwd,
                proxy_url=proxy_url,
                proxy_token=proxy_token,
                proxy_token_env=proxy_token_env,
                model_id=resolved_model,
                protocol=protocol,
                model_metadata=model_metadata,
                mcp_servers=mcp_servers,
                extra_env=extra_env,
                distro=persisted_distro or self._explicit_distro,
            )

        binary, source = resolve_fx_binary()
        if binary is None:
            raise CoderError(
                f"Pinned fx v{FX_RELEASE_VERSION} is not available ({source})",
                reason="fx_binary_missing",
                fix=f'"{sys.executable}" -m clio_coder.fx_packaging',
            )
        home_override = (Path(instance_home) / "fx-home") if instance_home else None
        _fx_home, fx_env = prepare_fx_home(
            session_id,
            proxy_url=proxy_url,
            proxy_token=proxy_token,
            proxy_token_env=proxy_token_env,
            model_id=resolved_model,
            protocol=protocol,
            model_metadata=model_metadata,
            home_override=home_override,
        )
        env = {**os.environ, **(dict(extra_env) if extra_env else {}), **fx_env}
        return {
            "argv": (str(binary), "acp"),
            "cwd": cwd,
            "agent_cwd": cwd,
            "env": env,
            "route": "local",
            "extra_write_roots": git_meta_roots,
            "mcp_servers": tuple(dict(row) for row in mcp_servers),
            "metadata": {
                "session_meta": {"_meta": {"fx": {"hooks": {"captureContent": False}}}},
            },
        }

    def _prepare_windows_wsl_launch(
        self,
        *,
        session_id: str,
        cwd: str,
        proxy_url: str,
        proxy_token: str,
        proxy_token_env: str,
        model_id: str,
        protocol: str,
        model_metadata: Mapping[str, Any] | None,
        mcp_servers: Sequence[Mapping[str, Any]],
        extra_env: Mapping[str, str] | None,
        distro: str = "",
    ) -> dict[str, Any]:
        probe = probe_wsl_fx(distro or self._explicit_distro)
        if not probe.available:
            raise CoderError(
                probe.detail or probe.message or "WSL2 is not ready for clio-coder",
                reason=probe.reason or "wsl_unavailable",
                fix=probe.fix,
            )
        wsl = wsl_executable()
        assert wsl is not None

        unc_home, posix_home = wsl_session_home_paths(probe.distro, session_id)
        existed_before = unc_home.exists()
        _fx_home, raw_env = prepare_fx_home(
            session_id,
            proxy_url=proxy_url,
            proxy_token=proxy_token,
            proxy_token_env=proxy_token_env,
            model_id=model_id,
            protocol=protocol,
            model_metadata=model_metadata,
            home_override=unc_home,
            env_home_path=posix_home,
        )

        try:
            agent_cwd = windows_to_wsl_path(cwd, probe.distro) if cwd else ""
            write_roots: list[str] = []
            if agent_cwd:
                write_roots.append(agent_cwd)
            write_roots.append(posix_home)
            if cwd:
                for meta_root in git_ops.worktree_git_write_roots(cwd):
                    mapped_meta = windows_to_wsl_path(str(meta_root), probe.distro)
                    if mapped_meta:
                        write_roots.append(mapped_meta)
            guest_argv = build_wsl_confined_argv(
                probe.fence,
                probe.fence_bin,
                fx_home_unc=unc_home,
                fx_home_posix=posix_home,
                write_roots=write_roots,
                target_argv=(probe.binary, "acp"),
            )
        except Exception as exc:  # noqa: BLE001
            cleanup_error = ""
            if not existed_before:
                try:
                    remove_wsl_session_home(probe.distro, session_id)
                except Exception as cleanup_exc:  # noqa: BLE001
                    cleanup_error = str(cleanup_exc)
            if isinstance(exc, CoderError):
                details = dict(exc.details)
                if cleanup_error:
                    details["cleanup_error"] = cleanup_error
                raise CoderError(str(exc), reason=exc.reason, fix=exc.fix, details=details) from exc
            raise CoderError(
                f"Failed to prepare WSL2 launch for clio-coder: {exc}",
                reason="wsl_launch_prepare_failed",
                details={"cleanup_error": cleanup_error} if cleanup_error else None,
            ) from exc

        shared_keys = list(raw_env.keys())
        if extra_env:
            for key in extra_env:
                if key not in shared_keys:
                    shared_keys.append(key)
        inherited_wslenv = os.environ.get("WSLENV", "").strip()
        wslenv = ":".join([*([inherited_wslenv] if inherited_wslenv else []), *shared_keys])
        env = {
            **os.environ,
            **(dict(extra_env) if extra_env else {}),
            **raw_env,
            "WSLENV": wslenv,
        }

        argv: list[str] = [wsl]
        if probe.distro:
            argv.extend(["-d", probe.distro])
        if agent_cwd:
            argv.extend(["--cd", agent_cwd])
        argv.append("--")
        argv.extend(guest_argv)

        return {
            "argv": tuple(argv),
            "cwd": cwd,
            "agent_cwd": agent_cwd,
            "env": env,
            "route": "wsl2",
            "confined_by_launcher": True,
            "confinement_mechanism": f"wsl_{probe.fence}",
            "mcp_servers": tuple(dict(row) for row in mcp_servers),
            "metadata": {
                "distro": probe.distro,
                "wsl_distro": probe.distro,
                "confinement_status": "selected_by_launcher",
                "confinement_mechanism": f"wsl_{probe.fence}",
                "session_meta": {"_meta": {"fx": {"hooks": {"captureContent": False}}}},
            },
        }

    # --- Optional duck-typed Git workspace helpers for Code view routes ---

    def inspect_repo(self, path: str) -> dict[str, Any]:
        info = git_ops.inspect_repo(path)
        return {
            "repo_root": str(info.repo_root),
            "head_commit": info.head_commit,
            "branch": info.branch,
            "dirty": info.dirty,
            "branches": list(info.branches),
            "worktrees": [
                {
                    "path": str(w.path),
                    "head": w.head,
                    "branch": w.branch,
                    "bare": w.bare,
                    "detached": w.detached,
                }
                for w in info.worktrees
            ],
        }

    def create_worktree(
        self,
        repo_path: str,
        worktree_root: str,
        *,
        branch_name: str | None = None,
        base_ref: str | None = None,
        slug: str | None = None,
    ) -> dict[str, Any]:
        resolved_base_branch = (base_ref or "").strip()
        if not resolved_base_branch:
            try:
                repo_info = git_ops.inspect_repo(repo_path)
                if repo_info.branch and repo_info.branch != "HEAD":
                    resolved_base_branch = repo_info.branch
            except Exception:  # noqa: BLE001
                resolved_base_branch = ""
        relativize = self._is_windows() and self._local_fx_override() is None
        wsl_git = wsl_git_version(self._explicit_distro) if relativize else ""
        info = git_ops.create_worktree(
            repo_path,
            worktree_root,
            branch_name=branch_name,
            base_ref=base_ref,
            slug=slug,
            relativize_for_wsl=relativize,
            wsl_git_version=wsl_git,
        )
        return {
            "repo_root": str(info.repo_root),
            "worktree_path": str(info.worktree_path),
            "branch": info.branch,
            "base_commit": info.base_commit,
            "base_branch": resolved_base_branch,
        }

    def remove_worktree(
        self,
        repo_root: str,
        worktree_path: str,
        *,
        branch_name: str | None = None,
    ) -> None:
        """Remove a provisioned worktree (used for session-creation rollback)."""
        if not repo_root or not worktree_path:
            return
        git_ops.remove_worktree(
            repo_root,
            worktree_path,
            force=True,
            delete_branch=bool(branch_name),
            branch_name=branch_name,
        )

    def worktree_diff(
        self,
        worktree_path: str,
        *,
        base_commit: str | None = None,
        base_branch: str | None = None,
        include_untracked: bool = True,
        max_bytes: int = 512_000,
    ) -> dict[str, Any]:
        st = git_ops.worktree_status(worktree_path, base_commit=base_commit)
        diff = git_ops.worktree_diff(
            worktree_path,
            base_commit=base_commit,
            include_untracked=include_untracked,
            max_bytes=max_bytes,
        )
        # Never guess a landing branch when the session did not record one.
        resolved_base_branch = (base_branch or "").strip()
        return {
            "worktree_path": str(diff.worktree_path),
            "branch": st.branch,
            "head_commit": st.head_commit,
            "base_ref": diff.base_ref,
            "base_branch": resolved_base_branch,
            "dirty": st.dirty,
            "patch": diff.diff_text,
            "unified_diff": diff.diff_text,
            "truncated": diff.truncated,
            "total_bytes": diff.total_bytes,
            "files": [
                {
                    "path": f.path,
                    "status": f.status,
                    "staged": f.staged,
                    "unstaged": f.unstaged,
                    "untracked": f.untracked,
                    "insertions": f.insertions,
                    "deletions": f.deletions,
                }
                for f in diff.files
            ],
        }

    def land_branch(
        self,
        worktree_path: str,
        *,
        base_branch: str,
        strategy: LandStrategy = "squash",
        message: str | None = None,
        title: str = "",
    ) -> dict[str, Any]:
        res = git_ops.land_branch(
            worktree_path,
            base_branch=base_branch,
            strategy=strategy,
            message=message,
            title=title,
        )
        return {
            "worktree_path": str(res.worktree_path),
            "branch": res.branch,
            "source_branch": res.branch,
            "base_branch": res.base_branch,
            "target_branch": res.base_branch,
            "outcome": res.outcome,
            "landed": res.landed,
            "base_before": res.base_before,
            "base_after": res.base_after,
            "commit_sha": res.base_after,
            "commits": [{"sha": c.sha, "subject": c.subject} for c in res.commits],
            "conflicts": list(res.conflicts),
            "messages": list(res.messages),
            "message": "; ".join(res.messages) if res.messages else "",
            "updated_checkout": res.updated_checkout,
            "thread_head": res.thread_head,
        }
