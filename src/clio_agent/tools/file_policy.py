"""File access policy and validation for CLIO tools — the ADVISORY twin of the OS fence.

This module is the pre-call, tool-boundary ADVISORY check: it produces typed,
model-actionable errors (``outside_allowed_roots`` etc.) on EVERY platform, including the
HPC/no-npm floor where no OS fence exists. It is the enforcing OS write-fence's twin, not its
replacement (owner decision #974.6): :func:`clio_agent.runtime.sandbox.wrap_confined` fences
what the advisory cannot SEE — the arbitrary writes a shell command or an MCP-server
subprocess performs AFTER the boundary check. Both boundaries derive their territory from the
ONE shared source :func:`clio_agent.runtime.sandbox.effective_write_roots` (whose base IS
this policy's ``allowed_roots``), so the advisory and the fence can never drift apart.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from clio_agent.platform_paths import resolve_existing_path, win_extended_path
from clio_agent.runtime import old_formats, trace

DEFAULT_MAX_FILE_SIZE_BYTES = 1 << 30
_SIZE_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?i?b?)?\s*$", re.IGNORECASE)
_SIZE_MULTIPLIERS = {
    "": 1,
    "b": 1,
    "k": 1000,
    "kb": 1000,
    "m": 1000**2,
    "mb": 1000**2,
    "g": 1000**3,
    "gb": 1000**3,
    "t": 1000**4,
    "tb": 1000**4,
    "ki": 1024,
    "kib": 1024,
    "mi": 1024**2,
    "mib": 1024**2,
    "gi": 1024**3,
    "gib": 1024**3,
    "ti": 1024**4,
    "tib": 1024**4,
}


def _default_allowed_roots() -> tuple[Path, ...]:
    """Default roots evaluated at policy-creation time, not module-import.

    Capturing Path.cwd() at module-import time was a footgun: the
    clio_agent package may be imported (via DSPy/litellm side effects)
    long before the agent process settles into its real working dir.
    Result: writes to the agent's actual cwd were rejected as 'outside
    allowed roots'. Defer evaluation so each FileAccessPolicy instance
    sees the current cwd at the moment it's constructed. The temp root is
    the platform temp dir (a literal ``/tmp`` resolved to ``<drive>:\\tmp``
    on Windows — issue #765), unless ``paths.allow_system_temp`` is off (TD56).

    A tool running for a session works in that session's workspace, which
    :func:`_with_active_workspace` adds. The process's own cwd is only where the
    server happened to start (a checkout, an install folder), not a place the
    session was given, so it stands in for a workspace only when none is bound.
    """
    from clio_agent.runtime.session_scratch import system_temp_roots  # noqa: PLC0415

    if _active_workspace_root() is not None:
        return tuple(system_temp_roots())
    return (Path.cwd(), *system_temp_roots())


def base_allowed_roots() -> tuple[Path, ...]:
    """The roots every workspace has beside its own: the configured ones, or the temp folders."""
    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.runtime.session_scratch import system_temp_roots  # noqa: PLC0415

    configured: tuple[Path, ...] = conf.resolve(
        "tools.file_policy.allowed_roots",
        env="CLIO_ALLOWED_ROOTS",
        default=(),
        cast=_parse_roots,
    )
    return tuple(_resolve_root(root) for root in configured or system_temp_roots())


def bound_workspace() -> bool:
    """Whether a workspace is bound here: a conversation's tool, and nothing of CLIO's own."""
    return _active_workspace_root() is not None


def workspace_allowed_roots(workspace_root: str) -> tuple[Path, ...]:
    """The roots a tool working in ``workspace_root`` has, read from that workspace alone.

    The same roots :meth:`FileAccessPolicy.from_env` gives while that workspace is bound
    (the workspace, its state and cache folders, its recorded folders, then the configured
    roots or the temp folders), but from no ambient context: neither the process cwd nor
    whichever session happens to be bound. One workspace always yields one territory.
    """
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    workspace = _resolve_root(Path(workspace_root).expanduser())
    roots: list[Path] = [
        workspace,
        paths.workspace_state_dir(workspace).resolve(),
        paths.workspace_cache_dir(workspace).resolve(),
    ]
    for root in (
        *_granted_roots_for(workspace),
        *base_allowed_roots(),
    ):
        if root not in roots:
            roots.append(root)
    return tuple(roots)


def _active_workspace_root() -> Path | None:
    """The active session's workspace root, when a tool is executing within one.

    A session must ALWAYS be able to read/write/shell inside its OWN workspace,
    even when ``CLIO_ALLOWED_ROOTS`` (default: temp dir, plus the process cwd when
    no workspace is bound) does not
    name it — otherwise the agent is locked out of the very workspace it was
    launched to work in and is forced to route shell through ``/tmp`` with
    absolute paths. Bound by ``tools.execution.tool_workspace_context`` during
    tool runs; ``None`` off-turn. A context can only be bound once execution is
    loaded. Read that resident module without importing the entire MCP client
    stack into a standalone installer. Any failure degrades to ``None``.
    """
    try:
        execution = sys.modules.get("clio_agent.tools.execution")
        if execution is None:
            return None
        raw = (execution.get_active_tool_workspace_root() or "").strip()
        return _resolve_root(Path(raw)) if raw else None
    except Exception:  # noqa: BLE001 - policy must never fail to build
        return None


def _narrowed_write_roots() -> tuple[Path, ...]:
    """The calling session's narrowed write territory (an isolated node), else ``()``."""
    from clio_agent.tools.write_scope import (  # noqa: PLC0415
        active_tool_write_root,
        narrowed_write_roots,
    )

    node = active_tool_write_root()
    return narrowed_write_roots(node, _active_workspace_root()) if node is not None else ()


def _granted_roots_for(workspace: Path | None) -> tuple[Path, ...]:
    """Root grants recorded for the active workspace (B5 #979.3), for the advisory twin.

    The fence (:func:`clio_agent.runtime.sandbox.effective_write_roots`) and this advisory
    check consult the SAME grant registry, so a recorded root grant widens both boundaries in
    lockstep and they can never drift (owner decision #974.6). ``None`` workspace / any failure
    degrades to no extra roots (never breaks policy construction).
    """
    if workspace is None:
        return ()
    try:
        from clio_agent.runtime.sandbox_roots import granted_write_roots  # noqa: PLC0415

        return granted_write_roots(str(workspace))
    except Exception:  # noqa: BLE001 - policy must never fail to build
        return ()


def _run_write_folders() -> tuple[Path, ...]:
    """The folders the active conversation's run may write (``sandbox.write``)."""
    from clio_agent.gact.run_sandbox import write_folders  # noqa: PLC0415

    return write_folders()


def _active_scratch_root() -> Path | None:
    """The active session's own scratch folder (TD56), ``None`` off-session or on failure."""
    try:
        from clio_agent.runtime.session_scratch import active_scratch_dir  # noqa: PLC0415

        return active_scratch_dir()
    except OSError as exc:  # resolving the folder's path failed: no scratch root
        trace.event("FILE-POLICY", "session_scratch_root_unavailable error=%r", exc)
        return None


def _with_active_workspace(resolved: list[Path]) -> tuple[Path, ...]:
    """Prepend the active workspace root, its recorded root grants, the run's own folders
    and the session's scratch folder (deduped) when bound."""
    workspace = _active_workspace_root()
    extra: list[Path] = []
    if workspace is not None and workspace not in resolved:
        extra.append(workspace)
    if workspace is not None:
        from clio_agent import paths  # noqa: PLC0415

        extra.extend(
            [
                paths.workspace_state_dir(workspace).resolve(),
                paths.workspace_cache_dir(workspace).resolve(),
            ]
        )
    for granted in (*_granted_roots_for(workspace), *_run_write_folders()):
        if granted not in resolved and granted not in extra:
            extra.append(granted)
    scratch = _active_scratch_root()
    if scratch is not None and scratch not in resolved and scratch not in extra:
        extra.append(scratch)
    if extra:
        return (*extra, *resolved)
    return tuple(resolved)


class FilePolicyError(ValueError):
    """Structured validation error raised before a tool touches a file."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        field: str,
        path: str | None = None,
        next_action: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.path = path
        self.next_action = next_action
        self.details = details or {}

    def to_result(self) -> dict[str, Any]:
        """Return a structured tool result error."""
        return {
            "error": {
                "type": "file_policy",
                "code": self.code,
                "message": self.message,
                "field": self.field,
                "path": self.path,
                "next_action": self.next_action,
                "details": self.details,
            }
        }


@dataclass(frozen=True)
class FileAccessPolicy:
    """Simple file policy for tool inputs and chart outputs."""

    allowed_roots: tuple[Path, ...]
    max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES
    allow_symlinks: bool = False
    #: When set (an isolated workflow node), writes are confined to these roots;
    #: reads still use ``allowed_roots``.
    write_roots: tuple[Path, ...] = ()

    @classmethod
    def from_env(cls) -> "FileAccessPolicy":
        """Build policy from config file, then CLIO_* environment variables."""
        from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

        roots = conf.resolve(
            "tools.file_policy.allowed_roots",
            env="CLIO_ALLOWED_ROOTS",
            default=_default_allowed_roots(),
            cast=_coerce_roots,
        )
        max_size = conf.resolve(
            "tools.file_policy.max_file_size_bytes",
            env="CLIO_MAX_FILE_SIZE_BYTES",
            default=DEFAULT_MAX_FILE_SIZE_BYTES,
            cast=_coerce_size_bytes("CLIO_MAX_FILE_SIZE_BYTES"),
        )
        allow_symlinks = conf.resolve(
            "tools.file_policy.allow_symlinks",
            env="CLIO_ALLOW_SYMLINKS",
            default=False,
            cast=conf.as_bool,
        )
        return cls(
            allowed_roots=_with_active_workspace([_resolve_root(root) for root in roots]),
            max_file_size_bytes=max_size,
            allow_symlinks=allow_symlinks,
            write_roots=_narrowed_write_roots(),
        )

    @classmethod
    def from_mapping(cls, env: Mapping[str, str]) -> "FileAccessPolicy":
        """Build policy from an explicitly-injected environment-like mapping.

        This is the injected-mapping path (used by tests and callers that pass an
        explicit ``env``); it deliberately does NOT consult the config file layer.
        The process-default path is :meth:`from_env`, which resolves through
        ``clio_agent.conf`` (file → env → default). The truthy coercion still
        routes through ``conf.as_bool`` so there is one truthy rule everywhere.
        """
        from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

        roots_raw = env.get("CLIO_ALLOWED_ROOTS", "")
        roots = _coerce_roots(roots_raw) if roots_raw.strip() else _default_allowed_roots()

        max_size_raw = env.get("CLIO_MAX_FILE_SIZE_BYTES", "")
        max_size = (
            _coerce_size_bytes("CLIO_MAX_FILE_SIZE_BYTES")(max_size_raw)
            if max_size_raw
            else DEFAULT_MAX_FILE_SIZE_BYTES
        )

        try:
            allow_symlinks = conf.as_bool(env.get("CLIO_ALLOW_SYMLINKS", "false"))
        except ValueError:
            allow_symlinks = False
        return cls(
            allowed_roots=_with_active_workspace([_resolve_root(root) for root in roots]),
            max_file_size_bytes=max_size,
            allow_symlinks=allow_symlinks,
            write_roots=_narrowed_write_roots(),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable policy snapshot."""
        return {
            "allowed_roots": [str(root) for root in self.allowed_roots],
            **({"write_roots": [str(r) for r in self.write_roots]} if self.write_roots else {}),
            "max_file_size_bytes": self.max_file_size_bytes,
            "allow_symlinks": self.allow_symlinks,
            "read_mode": "existing regular files under allowed roots",
            "write_mode": "explicit output paths under allowed roots",
        }

    def validate_read(
        self, path: str, *, field: str = "path", loads_whole_file: bool = False
    ) -> Path:
        """Validate a read-only file path and return its resolved path.

        ``max_file_size_bytes`` guards memory, so it applies only to a caller that
        loads the whole file (``loads_whole_file=True``: an edit, a diff capture, an
        image or document viewer). A reader that streams the file (ranged reads,
        search) holds only what it returns and may read a file of any size.
        """
        resolved = self._validate_read_location(path, field=field)
        if not os.path.isfile(win_extended_path(resolved)):
            raise self._error(
                code="not_a_file",
                message=f"Path is not a regular file: {resolved}",
                field=field,
                path=str(resolved),
                next_action="Provide a regular file path.",
            )
        if not loads_whole_file:
            return resolved
        size = os.stat(win_extended_path(resolved)).st_size
        if size > self.max_file_size_bytes:
            raise self._error(
                code="file_too_large",
                message=(
                    f"File size {size} exceeds the limit {self.max_file_size_bytes} for "
                    f"loading a whole file into memory: {resolved}"
                ),
                field=field,
                path=str(resolved),
                next_action=(
                    "fs_read_file reads any part of it (offset and limit) and fs_search "
                    "searches it; neither has this limit. To change or convert it, stream it "
                    "with a script through the shell. An operator can raise "
                    "tools.file_policy.max_file_size_bytes (CLIO_MAX_FILE_SIZE_BYTES)."
                ),
                details={"size_bytes": size, "max_file_size_bytes": self.max_file_size_bytes},
            )
        return resolved

    def validate_read_directory(self, path: str, *, field: str = "path") -> Path:
        """Validate directory inspection through the same read roots and link policy."""
        resolved = self._validate_read_location(path, field=field)
        if not os.path.isdir(win_extended_path(resolved)):
            raise self._error(
                code="not_a_directory",
                message=f"Path is not a directory: {resolved}",
                field=field,
                path=str(resolved),
                next_action="Provide an existing directory path.",
            )
        return resolved

    def validate_write_directory(self, path: str, *, field: str = "path") -> Path:
        """Validate an existing folder that an operation will write inside."""
        resolved = self.validate_read_directory(path, field=field)
        self._refuse_git_metadata(resolved, field=field)
        if not self._allowed_plugin_place(resolved, field):
            self._ensure_writable(resolved, field=field)
        return resolved

    def _validate_read_location(self, path: str, *, field: str) -> Path:
        """Resolve one approved existing read target before checking its entry type."""
        raw_path = _coerce_path(path, field=field)
        self._check_connected_storage(raw_path, field=field)
        if not self.allow_symlinks and _has_symlink(raw_path):
            raise self._error(
                code="symlink_denied",
                message=f"Symlinks are not allowed by file policy: {raw_path}",
                field=field,
                path=str(raw_path),
                next_action="Use a real file path or set CLIO_ALLOW_SYMLINKS=true.",
            )

        try:
            resolved = resolve_existing_path(raw_path)
        except FileNotFoundError as exc:
            raise self._error(
                code="file_not_found",
                message=f"File does not exist: {raw_path}",
                field=field,
                path=str(raw_path),
                next_action="Provide an existing file inside an allowed root.",
            ) from exc

        # Non-strict Windows resolution in the first check may stop before a deep link.
        if sys.platform == "win32" and resolved != raw_path:
            self._check_connected_storage(resolved, field=field)

        # The person's read rules (runtime.read_rules) decide, as the OS fence does for a
        # shell command, so a tool and a command get one answer. Blocked paths were
        # refused above; a path no rule allows asks for its folder.
        from clio_agent.runtime import plugin_places, read_rules  # noqa: PLC0415 - import cycle

        decision = read_rules.read_decision(resolved, (*self.allowed_roots, *self.write_roots))
        if (
            decision.action == read_rules.ACTION_ASK
            and not self.allows_source_read(resolved)
            and not plugin_places.opened(resolved)  # the person allowed this call to change it
        ):
            raise self._error(
                code="outside_allowed_roots",
                message=f"The person is asked before this is read ({decision.reason}): {resolved}"
                if decision.asked_for
                else (
                    f"Path is outside the folders this conversation may read: {resolved}. "
                    "Reading anywhere is turned off in the read rules."
                ),
                field=field,
                path=str(resolved),
                next_action="Ask the person for read access to the folder.",
                details={
                    "allowed_roots": [str(root) for root in self.allowed_roots],
                    "access": "read",
                },
            )
        return resolved

    def allows_source_read(self, path: Path) -> bool:
        """Recognize approved workspace copies without adding writable territory.

        Callers must still check credential exclusions and symlink policy. Shell
        children also require the OS fence before any command can execute.
        """
        from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415
        from clio_agent.runtime.storage_access import materialized_read_roots  # noqa: PLC0415

        resolved = path.resolve(strict=False)
        # Installed plugin content (its commands and skills name its own files) is
        # readable, never writable: snapshots are content-addressed copies.
        if resolved.is_relative_to((plugin_store_root(provision=False) / "snapshots").resolve()):
            return True
        return any(
            resolved.is_relative_to(approved)
            for root in self.allowed_roots
            for approved in materialized_read_roots(root)
        )

    def validate_write(
        self,
        path: str,
        *,
        field: str = "output_path",
        create_parent: bool = False,
        restores: bool = False,
    ) -> Path:
        """Validate an explicit output path and return its resolved path.

        ``restores`` is for bytes the file had before (Undo), which are put back in whatever
        format they are. Everything else CLIO writes is in a format it writes.
        """
        raw_path = _coerce_path(path, field=field)
        if not restores:
            self._refuse_old_format(raw_path, field=field)
        self._check_connected_storage(raw_path, field=field, write=True)
        self._refuse_git_metadata(raw_path, field=field)
        parent = raw_path.parent
        if not self.allow_symlinks and (_has_symlink(parent) or raw_path.is_symlink()):
            raise self._error(
                code="symlink_denied",
                message=f"Symlinks are not allowed by file policy: {raw_path}",
                field=field,
                path=str(raw_path),
                next_action="Use a real output path or set CLIO_ALLOW_SYMLINKS=true.",
            )
        allowed = self._allowed_plugin_place(parent.resolve(strict=False) / raw_path.name, field)
        try:
            resolved_parent = parent.resolve(strict=True)
        except FileNotFoundError as exc:
            if create_parent:
                resolved_parent = parent.resolve(strict=False)
                if not allowed:
                    self._ensure_writable(resolved_parent, field=field)
                self._refuse_git_metadata(resolved_parent / raw_path.name, field=field)
                parent.mkdir(parents=True, exist_ok=True)
                resolved_parent = parent.resolve(strict=True)
                return resolved_parent / raw_path.name
            raise self._error(
                code="parent_not_found",
                message=f"Output directory does not exist: {parent}",
                field=field,
                path=str(raw_path),
                next_action="Create the output directory inside an allowed root.",
            ) from exc
        if not allowed:
            self._ensure_writable(resolved_parent, field=field)
        self._refuse_git_metadata(resolved_parent / raw_path.name, field=field)
        return resolved_parent / raw_path.name

    def _allowed_plugin_place(self, path: Path, field: str) -> bool:
        """Whether ``path`` is where plugins and trust live and the person allowed this one
        write (:mod:`clio_agent.runtime.plugin_places`); ``False`` for any other path.

        Raises:
            FilePolicyError: ``plugin_place_protected``: nobody allowed it.
        """
        from clio_agent.runtime import plugin_places  # noqa: PLC0415 - avoid import cycle

        if plugin_places.place_of(path, (*self.allowed_roots, *self.write_roots)) is None:
            return False
        if plugin_places.opened(path):
            return True
        raise self._error(
            code=plugin_places.REASON,
            message=f"Plugins, CLIO's settings and records of trust are kept here: {path}",
            field=field,
            path=str(path),
            next_action="Change a plugin with make_plugin, which shows the person the change.",
        )

    def _refuse_old_format(self, path: Path, *, field: str) -> None:
        """Refuse a file of a format CLIO only reads (:mod:`clio_agent.runtime.old_formats`)."""
        if not old_formats.is_old_format(path):
            return
        modern = old_formats.modern_name(path)
        raise self._error(
            code=old_formats.REASON,
            # The next step is in the sentence too: a tool's refusal reaches the agent as its text.
            message=f"{old_formats.rule(path)}. Write {modern}.",
            field=field,
            path=str(path),
            next_action=f"Write {modern}.",
            details={"modern_path": str(modern)},
        )

    def _refuse_git_metadata(self, path: Path, *, field: str) -> None:
        """Refuse a write to a repository's ``.git``, as the sandbox does for commands.

        The OS fence keeps an agent's commands from writing ``.git``: hooks and config
        there run later, outside the sandbox, whenever the person uses git. File writes
        run in CLIO's own process, outside that fence, so the same line is drawn here.
        A ``.git`` file is refused too: its ``gitdir:`` line would point git elsewhere.
        """

        if not any(part.casefold() == GIT_METADATA_NAME for part in path.parts):
            return
        raise self._error(
            code="git_metadata_protected",
            message=f"Writing inside a repository's .git is not allowed: {path}",
            field=field,
            path=str(path),
            next_action=(
                "Leave .git to git. To record changes, use fs_git_commit, which asks "
                "the person first."
            ),
        )

    def _check_connected_storage(self, path: Path, *, field: str, write: bool = False) -> None:
        from clio_agent.runtime.read_rules import ReadBlockedError  # noqa: PLC0415
        from clio_agent.runtime.storage_access import check_storage_access  # noqa: PLC0415

        try:
            check_storage_access(path, write=write)
        except ReadBlockedError as exc:
            raise self._error(
                code=exc.reason,
                message=str(exc),
                field=field,
                path=str(path),
                next_action=(
                    "This path is blocked by the person's read rules (stored sign-in "
                    "tokens and API keys by default); no folder grant opens it. Work "
                    "without it, or ask the person for what you need."
                ),
                details={"rule": exc.rule.pattern, "rule_reason": exc.rule.reason},
            ) from exc
        except PermissionError as exc:
            raise self._error(
                code="connected_storage_access",
                message=str(exc),
                field=field,
                path=str(path),
                next_action="Use the connected-source setup or working-copy review in CLIO.",
            ) from exc

    def _ensure_allowed(self, path: Path, *, field: str) -> None:
        if any(_is_relative_to(path, root) for root in self.allowed_roots):
            return
        raise self._error(
            code="outside_allowed_roots",
            message=f"Path is outside allowed roots: {path}",
            field=field,
            path=str(path),
            next_action="Move the file under an allowed root or set CLIO_ALLOWED_ROOTS.",
            details={"allowed_roots": [str(root) for root in self.allowed_roots]},
        )

    def _ensure_writable(self, path: Path, *, field: str) -> None:
        if not self.write_roots:
            self._ensure_allowed(path, field=field)
            return
        if any(_is_relative_to(path, root) for root in self.write_roots):
            return
        raise self._error(
            code="outside_allowed_roots",
            message=f"Path is outside this node's folder: {path}",
            field=field,
            path=str(path),
            next_action=f"Write inside your node folder {self.write_roots[0]}; "
            "you may read the whole workspace.",
            details={"write_roots": [str(root) for root in self.write_roots]},
        )

    def _error(
        self,
        *,
        code: str,
        message: str,
        field: str,
        next_action: str,
        path: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> FilePolicyError:
        return FilePolicyError(
            code=code,
            message=message,
            field=field,
            path=path,
            next_action=next_action,
            details=details,
        )


def validate_read_path(path: str, *, field: str = "path", loads_whole_file: bool = False) -> Path:
    """Validate a read path with policy loaded from the environment.

    Pass ``loads_whole_file=True`` when the caller holds the whole file in memory
    (see :meth:`FileAccessPolicy.validate_read`).
    """
    return FileAccessPolicy.from_env().validate_read(
        path, field=field, loads_whole_file=loads_whole_file
    )


#: A repository's metadata entry; file writes never touch it (see ``_refuse_git_metadata``).
GIT_METADATA_NAME = ".git"


def validate_write_path(
    path: str,
    *,
    field: str = "output_path",
    create_parent: bool = False,
    restores: bool = False,
) -> Path:
    """Validate a write path with policy loaded from the environment.

    See :meth:`FileAccessPolicy.validate_write` for ``restores``.
    """
    return FileAccessPolicy.from_env().validate_write(
        path,
        field=field,
        create_parent=create_parent,
        restores=restores,
    )


def validate_positive_int(value: int, *, field: str, max_value: int | None = None) -> None:
    """Validate positive integer tool arguments."""
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise FilePolicyError(
            code="invalid_argument",
            message=f"{field} must be a positive integer.",
            field=field,
            next_action=f"Set {field} to a positive integer.",
            details={"received": value},
        )
    if max_value is not None and value > max_value:
        raise FilePolicyError(
            code="invalid_argument",
            message=f"{field} must be <= {max_value}.",
            field=field,
            next_action=f"Set {field} to {max_value} or less.",
            details={"received": value, "max": max_value},
        )


def validate_non_empty_string(value: str, *, field: str) -> None:
    """Validate required non-empty string arguments."""
    if isinstance(value, str) and value.strip():
        return
    raise FilePolicyError(
        code="invalid_argument",
        message=f"{field} must be a non-empty string.",
        field=field,
        next_action=f"Provide a non-empty {field}.",
        details={"received": value},
    )


def relative_base() -> Path | None:
    """The folder CLIO's own file tools resolve a relative path against, if one is bound.

    An isolated node's relative paths land in its own folder; otherwise in the active
    session's workspace root.
    """

    from clio_agent.tools.write_scope import active_tool_write_root  # noqa: PLC0415

    return active_tool_write_root() or _active_workspace_root()


def _coerce_path(raw: str, *, field: str) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise FilePolicyError(
            code="invalid_argument",
            message=f"{field} must be a non-empty string path.",
            field=field,
            next_action=f"Provide a non-empty {field}.",
            details={"received": raw},
        )
    path = Path(raw).expanduser()
    if not path.is_absolute():
        # Pin a relative fs_read/fs_write/fs_edit path to the active session's
        # workspace root (when a tool call has one bound) rather than the OS
        # process's own cwd. The managed backend process outlives its boot-time
        # cwd and can serve multiple workspaces, so Path.cwd() is only a
        # last-resort fallback for the app-less CLI grounding path.
        workspace_root = relative_base()
        if workspace_root is not None:
            base = workspace_root
        else:
            # No silent fallback: a managed session with no bound workspace root
            # falling back to the OS process's own cwd (the install directory, on
            # desktop) is exactly the failure mode this pin exists to avoid. The
            # app-less CLI grounding path legitimately has no workspace bound, so
            # this stays a typed trace event rather than a hard error.
            trace.event(
                "TOOLS",
                "relative %s fallback reason=no_active_workspace_root cwd=%s",
                field,
                Path.cwd(),
            )
            base = Path.cwd()
        path = base / path
    from clio_agent.runtime.workspace_folders import resolve_folder_location

    workspace = _active_workspace_root()
    if workspace is not None:
        try:
            path = resolve_folder_location(workspace, path) or path
        except PermissionError as exc:
            raise FilePolicyError(
                code="outside_allowed_roots",
                message=str(exc),
                field=field,
                path=str(path),
                next_action="Ask the user to permit this folder again.",
            ) from exc
    return path


def _resolve_root(root: Path) -> Path:
    try:
        return root.resolve(strict=False)
    except RuntimeError:
        return root.absolute()


def _parse_roots(value: Any) -> tuple[Path, ...]:
    """Parse YAML/env allowed-root declarations (possibly none)."""
    if isinstance(value, (list, tuple)):
        return tuple(Path(str(item)).expanduser() for item in value if str(item).strip())
    raw = str(value).strip()
    sep = os.pathsep if os.pathsep in raw else ","
    return tuple(Path(item.strip()).expanduser() for item in raw.split(sep) if item.strip())


def _coerce_roots(value: Any) -> tuple[Path, ...]:
    """Coerce YAML/env allowed-root declarations to non-empty paths."""
    return _parse_roots(value) or _default_allowed_roots()


def _coerce_size_bytes(field: str) -> Callable[[Any], int]:
    """Return a cast function for byte sizes with optional K/M/G/T suffixes."""

    def cast(value: Any) -> int:
        if isinstance(value, bool):
            raise FilePolicyError(
                code="invalid_policy",
                message=f"{field} must be a byte size, got {value!r}.",
                field=field,
                next_action=f"Set {field} to a positive byte size.",
            )
        if isinstance(value, int):
            number = value
        elif isinstance(value, float):
            number = int(value)
        else:
            match = _SIZE_PATTERN.match(str(value))
            if match is None:
                raise FilePolicyError(
                    code="invalid_policy",
                    message=f"{field} must be a byte size, got {value!r}.",
                    field=field,
                    next_action=f"Set {field} to a positive byte size.",
                )
            multiplier = _SIZE_MULTIPLIERS[(match.group(2) or "").lower()]
            number = int(float(match.group(1)) * multiplier)
        if number <= 0:
            raise FilePolicyError(
                code="invalid_policy",
                message=f"{field} must be positive.",
                field=field,
                next_action=f"Set {field} to a positive byte size.",
            )
        return number

    return cast


def _has_symlink(path: Path) -> bool:
    path = path if path.is_absolute() else Path.cwd() / path
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        # Windows verbatim paths require dot segments to be normalized before prefixing.
        entry = win_extended_path(os.path.normpath(current)) if sys.platform == "win32" else current
        if os.path.exists(entry) and os.path.islink(entry):
            return True
    return False


def _is_relative_to(path: Path, root: Path) -> bool:
    from clio_agent.platform_paths import path_is_within

    return path_is_within(path, root)
