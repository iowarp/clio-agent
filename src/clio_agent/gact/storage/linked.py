"""Read-on-demand source folders backed by existing fsspec implementations."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Callable, Iterator, cast
from urllib.parse import unquote, urlsplit

import requests
from clio_schemas.connected_resources import SourceCapabilities
from filelock import FileLock
from fsspec.implementations.local import LocalFileSystem

from clio_agent.gact.storage.adapters import safe_child, source_child, staged_file
from clio_agent.gact.storage.drive import _EXPORTS, _FOLDER
from clio_agent.gact.storage.globus import GlobusSource
from clio_agent.gact.storage.models import FileEntry, Manifest, SourceRecord
from clio_agent.gact.storage.names import listed_child, portable_name, resolve_remote
from clio_agent.gact.storage.sftp import SftpSource
from clio_agent.gact.storage.transfers import snapshot_revision
from clio_agent.platform_paths import atomic_replace, win_extended_path

if TYPE_CHECKING:
    from clio_agent.gact.storage.service import StorageService


def github_location(url: str, ref: str = "") -> tuple[str, str, str, str]:
    """Accept repository/folder links, with an explicit revision override."""
    parsed = urlsplit(url.strip())
    parts = [unquote(part) for part in parsed.path.strip("/").split("/")]
    if (
        parsed.scheme != "https"
        or parsed.netloc != "github.com"
        or parsed.query
        or parsed.fragment
        or len(parts) < 2
    ):
        raise ValueError("Paste a github.com repository or folder link")
    org, repo = parts[:2]
    repo = repo.removesuffix(".git")
    if not all(
        re.fullmatch(r"[A-Za-z0-9_.-]+", name) and name not in {".", ".."} for name in (org, repo)
    ):
        raise ValueError("Invalid GitHub repository link")
    folder = ""
    if len(parts) > 2:
        if len(parts) < 4 or parts[2] != "tree":
            raise ValueError("Paste a repository or folder link, not an individual file link")
        ref = ref or parts[3]
        folder = "/".join(parts[4:])
    if folder:
        FileEntry(path=folder, kind="directory")
    if ref and (len(ref) > 256 or any(ord(char) < 32 for char in ref)):
        raise ValueError("Invalid GitHub revision")
    return org, repo, ref, folder


class FsspecFolder:
    """Common bounded metadata traversal and reads; no provider download implementation."""

    capabilities = SourceCapabilities(supported_modes=["read_only"], link_folder=True)

    def __init__(self, fs: Any, root: str, *, writable: bool = False) -> None:
        self.fs, self.root = fs, root.rstrip("/")
        self.writable = writable
        self.skipped = 0

    def _location(self, remote: str) -> str:
        return posixpath.join(self.root, remote) if remote else self.root

    def _children(self, remote: str) -> list[str]:
        names = self.fs.ls(self._location(remote), detail=False)
        return [str(name).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] for name in names]

    def entries(
        self,
        folder: str = "",
        *,
        recursive: bool = True,
        progress: Callable[[int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> list[FileEntry]:
        """Index names and revisions without reading any file bodies.

        Names that cannot be written on every CLIO host are listed under a portable
        alias, keeping the provider's name in ``remote_path``; ``folder`` is a
        portable path from an earlier listing.
        """
        rows: list[FileEntry] = []
        self.skipped = 0
        remote_folder = ""
        if folder:
            FileEntry(path=folder, kind="directory")
            remote_folder = resolve_remote(folder, self._children)
        pending = [(self._location(remote_folder), folder, remote_folder)]
        while pending:
            folder, relative, remote_relative = pending.pop()
            gdrive = getattr(self.fs, "protocol", None) == "gdrive"
            listed: list[tuple[dict[str, Any], str, str]] = []
            for item in self.fs.ls(folder, detail=True):
                if cancelled is not None and cancelled():
                    raise InterruptedError("Folder indexing cancelled")
                name = str(item["name"]).replace("\\", "/")
                leaf = name.rstrip("/").rsplit("/", 1)[-1]
                prefix = folder.strip("/") + "/"
                if gdrive and name.startswith(prefix):
                    # gdrive-fsspec joins a Drive title onto its folder, and titles may hold "/".
                    leaf = name[len(prefix) :]
                mime = str(item.get("mimeType", ""))
                export = _EXPORTS.get(mime) if gdrive else None
                if export:
                    leaf += export[1]
                elif gdrive and mime.startswith("application/vnd.google-apps.") and mime != _FOLDER:
                    # Forms, maps and other native types have no file export.
                    self.skipped += 1
                    continue
                listed.append((item, name, leaf))
            seen: dict[str, int] = {}
            for _, _, leaf in listed:
                folded = (portable_name(leaf) or leaf).casefold()
                seen[folded] = seen.get(folded, 0) + 1
            for item, name, leaf in listed:
                kind = item.get("type")
                export = _EXPORTS.get(str(item.get("mimeType", ""))) if gdrive else None
                if (
                    kind not in {"file", "directory"}
                    or item.get("islink")
                    or (isinstance(item.get("mode"), int) and stat.S_ISLNK(item["mode"]))
                    or str(item.get("mode", "")) == "120000"
                ):
                    raise ValueError("Linked folders support regular files and directories only")
                if len(rows) >= 100_000:
                    raise ValueError("Select a smaller folder (limit 100,000 entries)")
                # Same-named siblings would overwrite each other in a local copy; key them
                # exactly as DriveSource does so browse, link and download agree.
                repeated = seen[(portable_name(leaf) or leaf).casefold()] > 1
                key = str(item.get("id") or leaf) if repeated else ""
                child = listed_child(relative, remote_relative, leaf, key)
                if child is None:
                    self.skipped += 1
                    continue
                path, remote = child
                revision = str(
                    item.get("sha")
                    or item.get("version")
                    or item.get("mtime")
                    or item.get("modifiedTime")
                    or ""
                )
                rows.append(
                    FileEntry(
                        path=path,
                        remote_path=remote,
                        kind=kind,
                        # Native exports and providers without a reported size are unknown,
                        # not empty; the read itself determines their bytes.
                        size=0
                        if kind == "directory"
                        else None
                        if export or item.get("size") is None
                        else int(item["size"]),
                        revision=revision,
                        locator=name,
                    )
                )
                if kind == "directory" and recursive:
                    pending.append((name, path, remote))
                if progress is not None:
                    progress(len(rows))
        return sorted(rows, key=lambda row: row.path)

    def open_read(self, entry: FileEntry) -> BinaryIO:
        """Delegate buffering and transport to fsspec."""
        return cast(BinaryIO, self.fs.open(entry.locator, "rb"))

    def apply(self, path: str, content: Path | None, expected: str | None) -> str | None:
        """Use the backend's writes, with revision checks and bounded root ownership."""
        if not self.writable:
            raise PermissionError("This linked folder is read only")
        FileEntry(path=path, kind="file")
        current = next((row for row in self.entries() if row.path == path), None)
        if (current.revision if current else None) != expected:
            raise ValueError("The original changed; review this edit again")
        remote = current.source_path if current else resolve_remote(path, self._children)
        target = self._location(remote)
        if getattr(self.fs, "protocol", None) == "gdrive" and current and current.locator != target:
            raise PermissionError(
                "Google documents must be edited in Google Drive, not as exported files"
            )
        if isinstance(self.fs, LocalFileSystem):
            target = source_child(Path(self.root), remote).as_posix()
        if content is None:
            if isinstance(self.fs, LocalFileSystem):
                os.unlink(win_extended_path(target))
            else:
                self.fs.rm_file(target)
            return None
        self.fs.makedirs(posixpath.dirname(target), exist_ok=True)
        if getattr(self.fs, "protocol", None) == "gdrive":
            # Reuse the fixed fsspec upload, including file-ID-preserving replacement.
            self.fs.put_file(str(content), target)
        else:
            # Local and SFTP implementations publish one staged file with rename.
            stage = posixpath.join(posixpath.dirname(target), ".clio-write-" + uuid.uuid4().hex)
            try:
                if isinstance(self.fs, LocalFileSystem):
                    shutil.copyfile(win_extended_path(content), win_extended_path(stage))
                    if current is not None:
                        shutil.copymode(win_extended_path(target), win_extended_path(stage))
                    atomic_replace(Path(stage), Path(target))
                else:
                    self.fs.put_file(win_extended_path(content), stage)
                    self.fs.mv(stage, target)
            finally:
                if isinstance(self.fs, LocalFileSystem):
                    if os.path.exists(win_extended_path(stage)):
                        os.unlink(win_extended_path(stage))
                elif self.fs.exists(stage):
                    self.fs.rm_file(stage)
        self.fs.invalidate_cache()
        return next(row.revision for row in self.entries() if row.path == path)


@contextmanager
def drive_folder(service: StorageService, record: SourceRecord) -> Iterator[FsspecFolder]:
    """Use gdrive-fsspec's anonymous mode until the folder actually requires sign-in."""
    from googleapiclient.errors import HttpError  # noqa: PLC0415

    from clio_agent.gact.storage.drive_filesystem import _ApprovedDrive  # noqa: PLC0415

    authenticated = service.auth.connected(record)
    if not authenticated and (record.sign_in_required or record.source.mode != "read_only"):
        raise PermissionError("Sign in to Google Drive to access this folder")
    token = service.auth.token(record) if authenticated else None
    fs = None
    try:
        fs = _ApprovedDrive(record.source.root, token, writable=record.linked_access != "read_only")
        # A children query can return an empty list even when the parent is private.
        # Check the selected folder before interpreting that result as an empty folder.
        metadata = fs.files.get(
            fileId=record.source.root, fields="id,mimeType", supportsAllDrives=True
        ).execute()
        if metadata.get("mimeType") != "application/vnd.google-apps.folder":
            raise ValueError("Select a Google Drive folder")
        yield FsspecFolder(fs, "", writable=record.linked_access != "read_only")
    except HttpError as exc:
        status = int(exc.resp.status)
        try:
            detail = json.loads(exc.content).get("error", {})
            reasons = {str(item.get("reason", "")) for item in detail.get("errors", [])}
            reasons.update(str(item.get("reason", "")) for item in detail.get("details", []))
            message = str(detail.get("message", "")).casefold()
        except (ValueError, AttributeError, TypeError):
            reasons, message = set(), ""
        if status == 429 or reasons & {
            "rateLimitExceeded",
            "userRateLimitExceeded",
            "dailyLimitExceeded",
            "quotaExceeded",
        }:
            raise ValueError("Google Drive is busy. Wait a little and try again.") from None
        if "unregistered callers" in message or reasons & {
            "keyInvalid",
            "accessNotConfigured",
            "API_KEY_INVALID",
            "SERVICE_DISABLED",
            "API_KEY_SERVICE_BLOCKED",
            "API_KEY_HTTP_REFERRER_BLOCKED",
            "API_KEY_IP_ADDRESS_BLOCKED",
        }:
            raise ValueError(
                "CLIO's Google Drive connection needs to be configured. "
                "This does not mean the folder is private."
            ) from None
        if authenticated and status == 401:
            service.auth.reject_token(record, token or "")
            raise PermissionError("Sign in to Google Drive again to access this folder") from None
        if not authenticated and status in {401, 403, 404}:
            record.sign_in_required = True
            service.store.put("source", record.source.id, record)
            raise PermissionError("Sign in to Google Drive to access this folder") from None
        raise ValueError(f"Google Drive could not access this folder (HTTP {status})") from None
    finally:
        if fs is not None:
            fs.srv.close()


@contextmanager
def linked_adapter(
    service: StorageService, record: SourceRecord, *, refresh: bool = False
) -> Iterator[Any]:
    """Reuse privately authenticated filesystems for one read or metadata operation."""
    provider = record.source.provider
    if provider == "github":
        org, repo, ref, root = github_location(record.source.root, record.configuration.github_ref)
        authenticated = service.auth.connected(record)
        if (record.sign_in_required or record.source.mode != "read_only") and not authenticated:
            raise PermissionError("Sign in to GitHub to access this repository")
        token = service.auth.token(record) if authenticated else None
        if authenticated and not record.sign_in_required:
            record.sign_in_required = True
            service.store.put("source", record.source.id, record)
        try:
            with service.github.filesystem(org, repo, ref, refresh=refresh, token=token) as fs:
                from clio_agent.gact.storage.github_source import GitHubSource

                yield GitHubSource(fs, root, writable=record.linked_access != "read_only")
        except (requests.HTTPError, FileNotFoundError) as exc:
            status = (
                exc.response.status_code
                if isinstance(exc, requests.HTTPError) and exc.response is not None
                else 404
            )
            if status not in {401, 403, 404}:
                raise
            if status == 401 and token:
                service.auth.reject_token(record, token)
                service.github.clear()
                raise PermissionError(
                    "GitHub sign-in expired or was revoked; sign in again"
                ) from None
            if not authenticated:
                record.sign_in_required = True
                service.store.put("source", record.source.id, record)
                raise PermissionError(
                    "Sign in to GitHub to access this repository, or check its address"
                ) from None
            from clio_agent.gact.storage.github_link import GitHubLink  # noqa: PLC0415

            # What the link can reach (app installation or missing scope), plainly.
            raise PermissionError(GitHubLink.of(service).denied_message()) from None
    elif provider == "google_drive":
        with drive_folder(service, record) as adapter:
            yield adapter
    elif provider == "obsidian":
        from clio_agent.gact.storage.obsidian import ObsidianFolder, ObsidianSource

        yield ObsidianFolder(
            ObsidianSource(
                record.source.root,
                writable=record.linked_access != "read_only",
                excluded=record.configuration.obsidian_excluded_folders,
            )
        )
    elif provider == "ndp":
        if refresh:
            from clio_agent.gact.storage.ndp_catalog import NDPSelection

            selection = service.store.get(
                "ndp-selection", record.configuration.ndp_selection_id, NDPSelection
            )
            selection.dataset = service.ndp.refresh(selection.dataset)
            service.store.put("ndp-selection", selection.id, selection)
        with service.adapter(record) as adapter:
            yield adapter
    elif provider == "s3":
        with service.adapter(record) as adapter:
            yield adapter
    elif provider == "local":
        yield FsspecFolder(
            LocalFileSystem(auto_mkdir=False),
            record.source.root,
            writable=record.linked_access != "read_only",
        )
    else:
        with service.adapter(record) as adapter:
            if isinstance(adapter, GlobusSource):
                # globusfs (and aiohttp under it) loads when a Globus folder is opened (#702).
                from clio_agent.gact.storage.globus_download import download_source  # noqa: PLC0415

                with download_source(adapter, service.auth) as filesystem:
                    yield filesystem
            elif isinstance(adapter, SftpSource):
                yield FsspecFolder(
                    adapter.fs, adapter.root, writable=record.linked_access != "read_only"
                )
            else:
                raise ValueError(
                    "This connection supports downloads; folder linking needs SFTP on the CLIO host"
                )


def link_folder(
    service: StorageService,
    record: SourceRecord,
    *,
    progress: Callable[[int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    operation_id: str | None = None,
) -> SourceRecord:
    """Publish an approved metadata index, without downloading the folder."""
    if operation_id is None:
        service.require_idle(record)
    from clio_agent.gact.storage.linked_changes import pending_edits

    if pending_edits(service, record).changes:
        raise ValueError("Publish or discard local edits before refreshing this link")
    if not record.connected:
        raise ValueError("Reconnect this source before linking its folder")
    with linked_adapter(service, record, refresh=bool(record.linked_manifest_id)) as adapter:
        entries = adapter.entries(progress=progress, cancelled=cancelled)
    paths = [entry.path.casefold() for entry in entries]
    if len(paths) != len(set(paths)):
        raise ValueError("This folder contains names that collide on the CLIO host")
    manifest = Manifest(
        id="link_" + uuid.uuid4().hex,
        source_id=record.source.id,
        revision=snapshot_revision(entries),
        entries=entries,
        hashes={},
    )
    if cancelled is not None and cancelled():
        raise InterruptedError("Folder indexing cancelled before publication")
    if operation_id is not None:
        from clio_agent.gact.storage.indexing import publish_index

        return publish_index(service, record, manifest, operation_id)
    service.store.put("manifest", manifest.id, manifest)
    record.linked_manifest_id = manifest.id
    service.store.put("source", record.source.id, record)
    return record


def linked_file(service: StorageService, record: SourceRecord, relative: str) -> Path:
    """Fetch only the requested indexed file into immutable, host-owned read cache."""
    FileEntry(path=relative, kind="file")
    identity = f"{record.source.id}/{record.linked_manifest_id}/{relative}"
    lock_root = service.store.root / ".read-locks"
    lock_root.mkdir(exist_ok=True)
    with FileLock(
        lock_root / (hashlib.sha256(identity.encode()).hexdigest() + ".lock"), timeout=30
    ):
        return _linked_file(service, record, relative)


def _linked_file(service: StorageService, record: SourceRecord, relative: str) -> Path:
    """Read under the per-file lock so concurrent previews share one cached result."""
    latest = service.get(record.source.workspace_id or "", record.source.id)
    if latest.linked_manifest_id != record.linked_manifest_id:
        raise ValueError("The folder link changed; refresh Files")
    if not record.connected or not record.linked_manifest_id:
        raise ValueError("Link or reconnect this source before reading its files")
    manifest = service.store.get("manifest", record.linked_manifest_id, Manifest)
    if manifest.source_id != record.source.id:
        raise ValueError("Linked folder ownership mismatch")
    selected = next(
        (row for row in manifest.entries if row.path == relative and row.kind == "file"), None
    )
    if selected is None:
        raise ValueError("Select a file in the linked folder")
    from clio_agent.gact.storage.linked_changes import staged_file as local_edit

    edited = local_edit(service, record, relative)
    if edited is not None:
        return edited
    destination = safe_child(service.store.root / record.source.id / manifest.id, relative)
    github = record.source.provider == "github"
    # Public GitHub bytes already checked against the approved blob hash need no network read.
    if github and not record.sign_in_required and os.path.isfile(win_extended_path(destination)):
        return destination
    # Check authorization even for a cached read after credentials were removed/restarted.
    with linked_adapter(service, record) as adapter:
        if github:
            metadata = adapter.fs.info(selected.locator)
            current = (
                selected
                if (
                    metadata.get("sha") == selected.revision
                    and metadata.get("size", 0) == selected.size
                    and metadata.get("type") == "file"
                    and str(metadata.get("mode", "")) != "120000"
                )
                else None
            )
        elif record.source.provider == "obsidian":
            from clio_agent.gact.storage.obsidian import ObsidianFolder

            if not isinstance(adapter, ObsidianFolder):
                raise ValueError("Knowledge source adapter changed")
            current = adapter.metadata(relative)
        else:
            current = next((row for row in adapter.entries() if row.path == relative), None)
        # Size is compared only when both index entries report one: native Drive exports
        # have no size, and indexes written before that was modeled stored 0 for them.
        if (
            current is None
            or current.revision != selected.revision
            or (
                current.size is not None
                and selected.size is not None
                and current.size != selected.size
            )
        ):
            raise ValueError("This linked file changed. Refresh the folder before opening it")
        if os.path.isfile(win_extended_path(destination)):
            return destination
        os.makedirs(win_extended_path(destination.parent), exist_ok=True)
        free = shutil.disk_usage(destination.parent).free
        if selected.size is not None and selected.size > free:
            # The disk, not a fixed cap, decides: a read past this point could not finish.
            raise ValueError(
                f"Insufficient capacity: opening this file copies {selected.size:,} bytes and "
                f"{free:,} are free; free space with connected_data_release, or read it by "
                "range (connected_data_open with range=true)"
            )
        git_digest = hashlib.sha1(f"blob {selected.size}\0".encode())
        with staged_file(destination) as stage:
            total = 0
            with (
                adapter.open_read(current) as reader,
                open(win_extended_path(stage), "wb") as writer,
            ):
                while chunk := reader.read(1024 * 1024):
                    total += len(chunk)
                    writer.write(chunk)
                    git_digest.update(chunk)
            if selected.size and total != selected.size:
                raise ValueError("The linked file changed while reading; refresh the folder")
            if record.source.provider == "github" and git_digest.hexdigest() != selected.revision:
                raise ValueError("The GitHub file changed; refresh the folder")
            latest = service.get(record.source.workspace_id or "", record.source.id)
            if latest.linked_manifest_id != record.linked_manifest_id:
                raise ValueError("The folder link changed while reading; refresh Files")
            atomic_replace(stage, destination)
            os.chmod(win_extended_path(destination), 0o400)
    return destination
