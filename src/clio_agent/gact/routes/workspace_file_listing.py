"""Non-blocking workspace file enumeration for browser and ``@`` surfaces."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from clio_agent.gact.resource_mime import detect_file_media_type
from clio_agent.gact.routes.workspace_file_policy import (
    hide_workspace_entry,
    is_internal_workspace_file_directory,
    skip_workspace_file_directory,
)
from clio_agent.runtime import trace
from clio_agent.runtime.sandbox import CHILD_CACHE_DIRNAME


def workspace_file_media_type(path: Path) -> str:
    """Detect one file from a bounded prefix using CLIO's pinned MIME table."""

    return detect_file_media_type(path)[0]


@dataclass(frozen=True)
class WorkspaceFileWalk:
    """A capped directory walk's entries plus an HONEST truncation signal.

    ``truncated`` is computed from the real walk, not inferred after the fact from a
    filtered subset of ``entries`` — a caller that drops entries (e.g. the repo-map
    endpoint excluding service storage) must not derive truncation from what is left
    over, or a walk that filled its cap entirely on excluded content reports
    ``truncated=False`` while silently showing an incomplete tree (#S3 review).
    """

    entries: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False


async def collect_workspace_file_entries(
    app: FastAPI,
    workspace_id: str,
    root: Path,
    *,
    limit: int,
    include_hidden: bool = True,
    exclude_service_storage: bool = False,
    worktree: bool = False,
) -> WorkspaceFileWalk:
    """Walk ``root`` off-loop and project managed inputs as visible Sources.

    ``.clio`` (agent state, sessions, uploaded-input copies) is walked like any other
    directory when ``include_hidden`` is true (the default, per owner ruling: there is
    no reason to hide it from the Files view) and ``exclude_service_storage`` is false.
    Two exceptions:

    - ``MANAGED_INPUT_DIRECTORY`` (``.clio/inputs``): its contents are surfaced below as
      friendly ``Sources/<resource_id>/<name>`` entries, so the raw subtree is skipped
      here to avoid showing the same uploaded file twice under two different paths.
    - ``CHILD_CACHE_DIRNAME`` (``.clio-child-cache``): the redirected APPDATA/TEMP/
      XDG_CACHE_HOME home for sandboxed MCP child processes, which can hold package- or
      provider-credential caches (security review). The folder itself is listed — the
      owner ruling is to show dot folders, and hiding its EXISTENCE would be a silent
      omission — but its contents are never walked; the entry instead carries a typed
      ``redacted`` reason. ``GET /files/read`` separately refuses to serve raw bytes
      from under it (see ``workspace_file_policy.workspace_read_redaction_reason``).

    ``include_hidden=False`` skips every dotfile/dot-directory generically (the
    client's "Hide dot files and folders" toggle). ``exclude_service_storage=True``
    instead skips only CLIO's own ``.clio``/``.clio-*`` service storage UP FRONT,
    during the walk itself — never as a post-walk filter, which would burn the cap on
    excluded content and then report an honest-looking ``truncated=False`` while
    silently truncating the user's own files (the repo-map endpoint's prior, narrower
    scope; unrelated ordinary dotfiles like ``.github`` still walk normally).

    At every level, non-dot entries are walked before dot entries so a huge ``.clio``
    (transcripts, ARC state, artifacts) can never starve the cap before the user's own
    files are reached.
    """

    allow_symlinks = False
    try:
        from clio_agent.tools.file_policy import FileAccessPolicy  # noqa: PLC0415

        policy = FileAccessPolicy.from_mapping(os.environ)
        allow_symlinks = policy.allow_symlinks
    except Exception as exc:  # noqa: BLE001 - failure recorded via trace.event
        trace.event(
            "WORKSPACE",
            "file policy unavailable for %s (%s); symlinks stay excluded",
            workspace_id,
            exc,
        )

    entries: list[dict[str, Any]] = []
    remaining = limit
    truncated = False

    def walk(directory: Path) -> None:
        nonlocal remaining, truncated
        try:
            # Non-dot entries sort first (`False < True`), so a directory's own
            # files/subfolders are always walked to completion before any of its
            # dot-prefixed siblings spend a single unit of the shared cap.
            children = sorted(
                directory.iterdir(),
                key=lambda path: (path.name.startswith("."), path.name),
            )
        except (OSError, PermissionError):
            return
        for child in children:
            if remaining <= 0:
                truncated = True
                return
            name = child.name
            relative_path = child.relative_to(root)
            relative = str(relative_path)
            if skip_workspace_file_directory(name):
                continue
            if relative_path == Path(".clio") / "inputs":
                # Surfaced separately below as Sources/<resource_id>/<name>.
                continue
            if exclude_service_storage and is_internal_workspace_file_directory(name):
                continue
            if not include_hidden and name.startswith("."):
                continue
            if hide_workspace_entry(root, child):
                continue
            try:
                if child.is_symlink() and not allow_symlinks:
                    continue
                is_directory = child.is_dir()
            except OSError:
                continue
            entry: dict[str, Any] = {
                "path": relative,
                "type": "dir" if is_directory else "file",
                "internal": False,
            }
            # Casefolded: stable on case-insensitive filesystems (macOS APFS,
            # Windows) — the same directory the read-redaction check refuses.
            redacted_contents = is_directory and name.casefold() == CHILD_CACHE_DIRNAME.casefold()
            if redacted_contents:
                entry["redacted"] = "sandbox_child_cache"
            if not is_directory:
                try:
                    stat = child.stat()
                    entry["size"] = stat.st_size
                    entry["media_type"] = workspace_file_media_type(child)
                    entry["modified"] = (
                        datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
                        .isoformat()
                        .replace("+00:00", "Z")
                    )
                except OSError:
                    pass
            entries.append(entry)
            remaining -= 1
            if is_directory and not redacted_contents:
                walk(child)

    await asyncio.to_thread(walk, root)

    if worktree:
        return WorkspaceFileWalk(entries=entries, truncated=truncated)

    sources = getattr(app.state, "connected_storage", None)
    if sources is not None:
        from clio_agent.gact.storage.workspace_files import connected_file_entries

        connected, sources_truncated = await asyncio.to_thread(
            connected_file_entries, sources, workspace_id, max(0, remaining)
        )
        entries.extend(connected)
        truncated = truncated or sources_truncated

    store = getattr(app.state, "resource_store", None)
    if store is None:
        return WorkspaceFileWalk(entries=entries, truncated=truncated)
    resolved_root = root.resolve(strict=False)
    for record in store.list(workspace_id):
        if record.state != "ready" or not record.workspace_path:
            continue
        source_path = Path(record.workspace_path).expanduser().resolve(strict=False)
        try:
            from clio_agent.paths import workspace_state_dir

            if source_path.is_relative_to(resolved_root):
                source_relative = source_path.relative_to(resolved_root)
            else:
                source_relative = source_path.relative_to(workspace_state_dir(root).resolve())
                source_relative = Path(".clio-agent/local") / source_relative
            stat = source_path.stat()
        except (OSError, ValueError):
            continue
        entries.append(
            {
                "path": source_relative.as_posix(),
                "display_path": f"Sources/{record.id}/{record.name}",
                "type": "file",
                "internal": False,
                "source": "managed_input",
                "resource_id": record.id,
                "size": stat.st_size,
                "media_type": record.detected_mime or "application/octet-stream",
                "modified": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z"),
            }
        )
    return WorkspaceFileWalk(entries=entries, truncated=truncated)


def resolve_managed_input(app: Any, workspace_id: str, root: Path, path: str) -> Path | None:
    """Resolve a virtual Files entry only for a registered source in this workspace."""
    from clio_agent.paths import workspace_state_dir

    sources = getattr(app.state, "connected_storage", None)
    if sources is not None:
        from clio_agent.gact.storage.workspace_files import resolve_connected_input

        connected = resolve_connected_input(sources, workspace_id, path)
        if connected is not None:
            return connected

    prefix = Path(".clio-agent/local")
    requested = Path(path)
    if not requested.is_relative_to(prefix) or ".." in requested.parts:
        return None
    storage = workspace_state_dir(root).resolve()
    target = (storage / requested.relative_to(prefix)).resolve()
    if not target.is_relative_to(storage / "inputs"):
        return None
    store = getattr(app.state, "resource_store", None)
    if store is not None and any(
        record.state == "ready"
        and record.workspace_path
        and Path(record.workspace_path).resolve() == target
        for record in store.list(workspace_id)
    ):
        return target
    return None


def resolve_workspace_plan_file(root: Path, path: str) -> Path | None:
    """Resolve a session plan this workspace wrote, so the app can open and cite it.

    Plans live in the workspace's state directory, outside its root. Only a Markdown file
    directly inside ``<workspace state>/plans`` resolves, by its recorded absolute path or
    as ``.clio-agent/local/plans/<name>.md``.
    """
    from clio_agent.paths import workspace_state_dir

    requested = Path(path)
    if ".." in requested.parts:
        return None
    plans = (workspace_state_dir(root) / "plans").resolve()
    prefix = Path(".clio-agent/local/plans")
    if requested.is_absolute():
        target = requested.resolve()
    elif requested.is_relative_to(prefix):
        target = (plans / requested.relative_to(prefix)).resolve()
    else:
        return None
    if target.parent != plans or target.suffix.casefold() != ".md":
        return None
    return target


__all__ = [
    "WorkspaceFileWalk",
    "collect_workspace_file_entries",
    "resolve_workspace_plan_file",
    "workspace_file_media_type",
]
