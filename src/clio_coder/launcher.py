"""``CoderLauncher`` — dynamically loaded by CLIO's ACP client when the coding plugin is installed.

Implements the duck-typed launcher contract (``check_availability``,
``prepare_launch``, ``map_path_to_agent``, ``map_path_from_agent``,
``cleanup_session``) plus optional Git workspace/diff/land helpers, so CLIO core
never imports ``clio_coder`` directly.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import sysconfig
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from clio_coder import git_ops, object_store, profile, provider_auth
from clio_coder.fx_home import prepare_fx_home, remove_fx_home, session_home
from clio_coder.fx_packaging import (
    FX_RELEASE_MANIFEST,
    FX_RELEASE_VERSION,
    detect_platform_key,
    resolve_fx_binary,
)
from clio_coder.task_report import prepare_task, task_brief, task_report
from clio_coder.types import CoderError, LandStrategy
from clio_coder.wsl import (
    HOST_GIT_UNSUPPORTED,
    build_wsl_confined_argv,
    probe_wsl_fx,
    remove_wsl_session_home,
    select_wsl_distro,
    windows_to_wsl_path,
    wsl_executable,
    wsl_git_version,
    wsl_session_home_paths,
    wsl_to_windows_path,
)

_HOST_GIT_FIX = "Upgrade Git for Windows to 2.48 or newer (e.g. winget upgrade Git.Git)."


def _runtime_env() -> dict[str, str]:
    """Keep platform and Git discovery, not the host's API keys or Python import paths."""
    allowed = {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "USER",
        "USERNAME",
        "SHELL",
        "TERM",
        "GIT_EXEC_PATH",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    }
    return {k: v for k, v in os.environ.items() if k.upper() in allowed}


def installed_entry_point() -> Path:
    """Use this installation's console script, never a checkout or PATH substitute."""
    name = "clio-coder.exe" if os.name == "nt" else "clio-coder"
    script = Path(sysconfig.get_path("scripts")) / name
    if not script.is_file() or not os.access(script, os.X_OK):
        raise CoderError(
            f"Required clio-coder executable not found at {script}",
            reason="clio_coder_missing",
            fix="Reinstall CLIO with the packaged clio-coder executable.",
        )
    return script


class CoderLauncher:
    """Native (Linux/macOS) and interim WSL2 (Windows) launcher for ``clio-coder`` on ``fx``."""

    task_report = staticmethod(task_report)
    prepare_task = staticmethod(prepare_task)
    task_brief = staticmethod(task_brief)
    session_command_receipt = staticmethod(profile.install_receipt)

    def __init__(self, *, wsl_distro: str = "") -> None:
        self._explicit_distro = wsl_distro.strip()

    def _is_windows(self) -> bool:
        return sys.platform == "win32"

    def session_commands(
        self, binding: Mapping[str, Any], *, model_proxy: bool
    ) -> dict[str, dict[str, Any]]:
        """Expose native commands only on a bound, isolated Code connection."""
        if (
            model_proxy
            or not binding.get("repo_root")
            or not binding.get("branch")
            or not binding.get("worktree_path")
            or binding.get("cwd") != binding["worktree_path"]
        ):
            return {}
        local = binding.get("route") == "local" and not self._is_windows()
        return {
            name: {
                "qualifier": "fx",
                "description": description,
                "argument_hint": hint,
                "read_only": ("list", "show", "path"),
                "mutations": {
                    verb: f"gact.code.{name}.{verb}"
                    for verb in ("add", "remove", "clear", "create", "install")
                },
                "change_reason": "user_requested_fx_profile_change",
                "disabled_reason": "" if local else "fx_profile_not_local",
                "disabled_detail": "" if local else "Management needs a local fx profile.",
            }
            for name, (description, hint) in profile.PROFILE_COMMANDS.items()
        }

    def run_session_command(
        self,
        command: str,
        words: list[str],
        *,
        binding: Mapping[str, Any],
        instance_home: Path,
        folder: Callable[[str], str],
        run_confined: Callable[..., str],
    ) -> dict[str, Any]:
        """Use a fresh confined native profile for configuration edits."""
        if binding.get("route") != "local" or self._is_windows():
            raise CoderError("Management needs a local fx profile.", reason="fx_profile_not_local")
        object_store.object_environment(
            Path(binding["cwd"]), Path(binding["repo_root"]), branch=binding["branch"]
        )
        binary, reason = resolve_fx_binary()
        if binary is None:
            raise CoderError(reason, reason="fx_binary_missing")
        return profile.manage_profile(
            command,
            words,
            binding=binding,
            instance_home=instance_home,
            executable=installed_entry_point(),
            binary=binary.resolve(),
            folder=folder,
            run_confined=run_confined,
        )

    def _local_fx_override(self) -> Path | None:
        env_bin = os.environ.get("CLIO_FX_BIN", "").strip()
        if not env_bin:
            return None
        binary, reason = resolve_fx_binary()
        if binary is None:
            raise CoderError(reason, reason="invalid_engine_override")
        return binary

    @staticmethod
    def _probe_windows_host_git(cwd: str | None = None) -> tuple[str, str, str]:
        """Return ``(version_line, probe_reason, probe_error)`` without raising on missing/broken Git."""
        try:
            return git_ops.host_git_version(cwd), "", ""
        except CoderError as exc:
            return "", exc.reason or "git_probe_failed", str(exc)
        except OSError as exc:
            return "", "git_exec_failed", str(exc)

    @staticmethod
    def _windows_host_git_unavailable(
        host_git: str,
        probe_reason: str,
        probe_error: str,
    ) -> dict[str, Any]:
        min_label = git_ops.min_relative_worktree_git_label()
        found_label = git_ops.format_git_version_found(host_git)
        if found_label != "none":
            message = f"Needs Git {min_label} or newer on Windows (found {found_label})"
        elif probe_reason == "git_not_found":
            message = f"Needs Git {min_label} or newer on Windows (not found)"
        elif probe_reason:
            message = f"Needs Git {min_label} or newer on Windows (probe failed)"
        else:
            message = f"Needs Git {min_label} or newer on Windows"
        details: dict[str, Any] = {
            "side": "host",
            "host_git": host_git,
            "min_version": min_label,
        }
        if probe_reason:
            details["probe_reason"] = probe_reason
        if probe_error:
            details["probe_error"] = probe_error
        return {
            "available": False,
            "reason": HOST_GIT_UNSUPPORTED,
            "message": message,
            "fix": _HOST_GIT_FIX,
            "route": "unavailable",
            "details": details,
        }

    def check_availability(self) -> dict[str, Any]:
        """Return availability and concise hover reason for the Plugins UI."""
        try:
            executable = installed_entry_point()
            availability = self._engine_availability()
        except CoderError as exc:
            return {"available": False, "route": "unavailable", **exc.to_dict()}
        details = availability.setdefault("details", {})
        if "binary" in details:
            details["engine_binary"] = details.pop("binary")
        details["binary"] = str(executable)
        return availability

    def _engine_availability(self) -> dict[str, Any]:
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
            host_git, git_probe_reason, git_probe_error = self._probe_windows_host_git()
            if not git_ops.git_version_meets_minimum(host_git):
                return self._windows_host_git_unavailable(
                    host_git, git_probe_reason, git_probe_error
                )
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
                        "host_git": host_git,
                        "wsl_git": probe.git_version,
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
                    "host_git": host_git,
                    "wsl_git": probe.git_version,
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
        resolved_distro = distro.strip() or select_wsl_distro(self._explicit_distro)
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
        resolved_distro = distro.strip() or select_wsl_distro(self._explicit_distro)
        return wsl_to_windows_path(agent_path, resolved_distro)

    def cleanup_session(
        self,
        session_id: str,
        *,
        instance_home: str,
        route: str = "",
        distro: str = "",
    ) -> None:
        errors: list[str] = []
        if instance_home:
            home = Path(instance_home) / "fx-home"
            if home.exists():
                try:
                    shutil.rmtree(home)
                except OSError as exc:
                    errors.append(f"local fx-home {home}: {exc}")
        try:
            remove_fx_home(session_id)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"default fx-home: {exc}")
        if self._is_windows() and (route.strip().lower() == "wsl2" or distro.strip()):
            resolved_distro = distro.strip() or select_wsl_distro(self._explicit_distro)
            if resolved_distro:
                try:
                    remove_wsl_session_home(resolved_distro, session_id)
                except CoderError as exc:
                    errors.append(str(exc))
        if errors:
            raise CoderError(
                f"Session home cleanup failed for {session_id}: {'; '.join(errors)}",
                reason="session_cleanup_failed",
                session_id=session_id,
                cleanup_errors=errors,
            )

    def prepare_launch(
        self,
        *,
        session_id: str,
        cwd: str,
        instance_home: str,
        proxy_url: str | None = None,
        proxy_token: str | None = None,
        proxy_token_env: str = "",
        model_id: str = "",
        protocol: str = "openai-chat-completions",
        model_metadata: Mapping[str, Any] | None = None,
        mcp_servers: Sequence[Mapping[str, Any]] = (),
        extra_env: Mapping[str, str] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Prepare ``FX_HOME`` and return a launch-plan dict for CLIO's ACP client."""
        installed_entry_point()
        if proxy_url or proxy_token or not model_metadata or not model_metadata.get("base_url"):
            raise CoderError(
                "clio-coder needs the selected provider's direct route",
                reason="coder_route_missing",
            )
        resolved_model = model_id.strip()
        if not resolved_model:
            raise CoderError("Select a model first", reason="model_not_configured")
        persisted_distro = (
            str(metadata.get("wsl_distro") or metadata.get("distro") or "").strip()
            if isinstance(metadata, Mapping)
            else ""
        )
        if not metadata or not metadata.get("repo_root") or metadata.get("worktree_path") != cwd:
            raise CoderError("Missing the thread's isolated worktree", reason="worktree_not_owned")
        objects = object_store.object_environment(
            Path(cwd), Path(metadata["repo_root"]), branch=metadata["branch"]
        )
        git_meta_roots = tuple(str(p) for p in git_ops.worktree_git_write_roots(cwd))
        if not git_meta_roots or git_ops._worktree_branch_from_gitdir(
            Path(git_meta_roots[0])
        ) != metadata.get("branch"):
            raise CoderError("The checkout changed branches", reason="worktree_binding_changed")

        approved = metadata.get("command_profile", {})
        if self._is_windows() and self._local_fx_override() is None:
            if approved or os.environ.get("CLIO_CODE_FX_PROFILE_MCP_SERVERS", "").strip():
                raise CoderError(
                    "Cannot forward a host profile to WSL.", reason="fx_profile_not_local"
                )
            plan = self._prepare_windows_wsl_launch(
                session_id=session_id,
                cwd=cwd,
                model_id=resolved_model,
                protocol=protocol,
                model_metadata=model_metadata,
                mcp_servers=mcp_servers,
                extra_env={**(extra_env or {}), **objects},
                distro=persisted_distro or self._explicit_distro,
            )
            return self._coder_plan(plan, session_id, metadata)

        home_override = session_home(Path(instance_home)) if instance_home else None
        servers = profile.approved_servers(approved, mcp_servers)
        _fx_home, fx_env = prepare_fx_home(
            session_id,
            base_url=model_metadata["base_url"],
            authenticated=model_metadata["authenticated"],
            model_id=resolved_model,
            protocol=protocol,
            model_metadata=model_metadata["limits"],
            home_override=home_override,
            extra_settings={"workspaces": approved["workspaces"]}
            if approved.get("workspaces")
            else None,
        )
        # Only ACP may supply servers; never trust a worker-written machine profile.
        (_fx_home / "mcp.json").unlink(missing_ok=True)
        env = {**_runtime_env(), **(extra_env or {}), **fx_env, **objects}
        return self._coder_plan(
            {
                "cwd": cwd,
                "agent_cwd": cwd,
                "env": env,
                "route": "local",
                "extra_write_roots": git_meta_roots,
                "mcp_servers": tuple(dict(row) for row in servers),
            },
            session_id,
            metadata,
        )

    @staticmethod
    def settle_workspace(binding: Mapping[str, Any]) -> None:
        """Make verified commits readable from the original repository, without landing."""
        object_store.absorb_thread_objects(
            Path(binding["worktree_path"]), Path(binding["repo_root"]), branch=binding["branch"]
        )

    @staticmethod
    def _coder_plan(
        plan: dict[str, Any], sid: str, metadata: Mapping[str, Any] | None
    ) -> dict[str, Any]:
        """Run the installed package, never a module from the repository under edit."""
        env = plan["env"]
        if plan["route"] == "wsl2":
            env["CLIO_CODER_GUEST_ARGV"] = json.dumps(plan.pop("argv"))
            env["CLIO_CODER_GUEST_CWD"] = plan["agent_cwd"]
        else:
            env.pop("CLIO_CODER_GUEST_ARGV", None)
            binary, reason = resolve_fx_binary()
            if binary is None:
                raise CoderError(reason, reason="fx_binary_missing")
            env["CLIO_FX_BIN"] = str(binary.resolve())
        env["CLIO_CODER_WORKSPACE"] = json.dumps(
            {
                key: (metadata or {}).get(key, "")
                for key in ("repo_root", "branch", "worktree_path", "base_commit")
            }
        )
        env["PYTHONSAFEPATH"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        plan["argv"] = (str(installed_entry_point()), "acp", "--session", sid)
        plan.setdefault("metadata", {})["expected_agent_name"] = "clio-coder"
        plan["metadata"]["inherit_env"] = False
        return plan

    def _prepare_windows_wsl_launch(
        self,
        *,
        session_id: str,
        cwd: str,
        model_id: str,
        protocol: str,
        model_metadata: Mapping[str, Any],
        mcp_servers: Sequence[Mapping[str, Any]],
        extra_env: Mapping[str, str] | None,
        distro: str = "",
    ) -> dict[str, Any]:
        host_git, git_probe_reason, git_probe_error = self._probe_windows_host_git(cwd or None)
        if not git_ops.git_version_meets_minimum(host_git):
            unavail = self._windows_host_git_unavailable(
                host_git, git_probe_reason, git_probe_error
            )
            raise CoderError(
                str(unavail["message"]),
                reason=HOST_GIT_UNSUPPORTED,
                fix=_HOST_GIT_FIX,
                details=dict(unavail["details"]),
            )
        probe = probe_wsl_fx(distro or self._explicit_distro)
        if not probe.available:
            raise CoderError(
                probe.detail or probe.message or "WSL2 is not ready for clio-coder",
                reason=probe.reason or "wsl_unavailable",
                fix=probe.fix,
                distro=probe.distro,
                wsl_git=probe.git_version,
            )
        if mcp_servers and probe.networking != "mirrored":
            raise CoderError(
                "The Windows loopback MCP bridge needs mirrored WSL networking. "
                "Provider sign-in and inference do not use that bridge.",
                reason="wsl_mcp_bridge_unreachable",
            )
        wsl = wsl_executable()
        assert wsl is not None

        unc_home, posix_home = wsl_session_home_paths(probe.distro, session_id)
        existed_before = unc_home.exists()

        try:
            _fx_home, raw_env = prepare_fx_home(
                session_id,
                base_url=model_metadata["base_url"],
                authenticated=model_metadata["authenticated"],
                model_id=model_id,
                protocol=protocol,
                model_metadata=model_metadata["limits"],
                home_override=unc_home,
                env_home_path=posix_home,
            )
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
            target = [probe.binary, "acp"]
            if model_metadata["authenticated"]:
                target = [
                    "/usr/bin/python3",
                    "-I",
                    "-S",
                    "-c",
                    Path(provider_auth.__file__).read_text(encoding="utf-8"),
                    *target,
                ]
            guest_argv = build_wsl_confined_argv(
                probe.fence,
                probe.fence_bin,
                fx_home_unc=unc_home,
                fx_home_posix=posix_home,
                write_roots=write_roots,
                target_argv=target,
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
                    shared_keys.append(
                        key + "/p"
                        if key in {"GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"}
                        else key
                    )
        wslenv = ":".join(shared_keys)
        env = {
            **_runtime_env(),
            **(dict(extra_env) if extra_env else {}),
            **raw_env,
            "WSLENV": wslenv,
            "CLIO_CODER_GUEST_PIN": FX_RELEASE_MANIFEST[probe.platform_key].binary_sha256,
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
            "extra_write_roots": tuple(str(p) for p in git_ops.worktree_git_write_roots(cwd)),
            "confinement_mechanism": f"wsl_{probe.fence}",
            "mcp_servers": tuple(dict(row) for row in mcp_servers),
            "metadata": {
                "distro": probe.distro,
                "wsl_distro": probe.distro,
                "guest_confinement": f"wsl_{probe.fence}",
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
        wsl_git = wsl_git_version(select_wsl_distro(self._explicit_distro)) if relativize else ""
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


# Already installed coding plugins reference this attribute.
FxCoderLauncher = CoderLauncher
