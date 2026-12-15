"""Explicit source materialization with durable progress and immutable baselines."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from typing import Literal

from clio_agent.gact.storage.adapters import SourceAdapter, file_hash, safe_child
from clio_agent.gact.storage.filesystem import is_link, walk
from clio_agent.gact.storage.models import FileEntry, Manifest, SourceRecord, TransferOperation
from clio_agent.gact.storage.names import plain_error
from clio_agent.gact.storage.store import SourceStore
from clio_agent.platform_paths import (
    atomic_replace,
    copytree_extended,
    rmtree_extended,
    win_extended_path,
)


class TransferCancelled(RuntimeError):
    """A user cancelled this operation; completed baselines remain intact."""


def check_cancel(store: SourceStore, operation_id: str) -> None:
    """Observe durable cancellation between reads and file operations."""
    if store.get("operation", operation_id, TransferOperation).cancel_requested:
        raise TransferCancelled("Transfer cancelled")


def check_grant_active(provider: str) -> None:
    """Fail closed when a remote capability grant covering ``provider`` is revoked."""
    from clio_agent.grants import GrantError, get_active_remote_grant_session  # noqa: PLC0415

    session = get_active_remote_grant_session()
    if session is None or not session.covers_provider(provider):
        return
    if session.is_provider_revoked(provider):
        raise GrantError(
            "grant_revoked",
            f"Remote grant for {provider} has been revoked.",
            detail={"provider": provider, "grant_id": session.grant_id_for(provider)},
        )


def snapshot_revision(entries: list[FileEntry]) -> str:
    """Identify the exact ordered provider revision snapshot."""
    payload = json.dumps([entry.model_dump() for entry in entries], sort_keys=True).encode()
    return hashlib.sha256(payload).hexdigest()


def make_read_only(root: Path) -> None:
    """Remove filesystem write bits from an owned baseline and its contents."""
    for directory, _, files in walk(root, topdown=False):
        for name in files:
            os.chmod(win_extended_path(directory / name), 0o444)
        os.chmod(win_extended_path(directory), 0o555)


def remove_owned_tree(path: Path, owner_root: Path) -> None:
    """Remove only a checked descendant of a namespaced ownership root."""
    path.resolve().relative_to(owner_root.resolve())
    if path.resolve() == owner_root.resolve() or is_link(path):
        raise ValueError("Refusing to remove a storage ownership root or symlink")
    if not os.path.exists(win_extended_path(path)):
        return
    for directory, names, files in walk(path):
        for name in names:
            child = Path(directory) / name
            if is_link(child):
                raise ValueError("Refusing cleanup through a linked directory")
        os.chmod(win_extended_path(directory), 0o700)
        for name in files:
            child = Path(directory) / name
            if not is_link(child):
                os.chmod(win_extended_path(child), 0o600)
    rmtree_extended(path)


def _unchanged_files(
    store: SourceStore, record: SourceRecord, owner_root: Path, entries: list[FileEntry]
) -> dict[str, tuple[Path, str]]:
    """Files of the previous copy that ``entries`` still name unchanged, with their hash.

    Each download of a selection publishes a new immutable snapshot of every selected
    file. Fetching an unchanged file again filled the disk: a 1.2 GB sensor file was
    copied into four snapshots as an agent downloaded the rest of a dataset one file at
    a time. A file with the same path, revision and size as in the previous snapshot,
    whose bytes are there and hashed, is hard-linked into the new snapshot instead.
    """
    if not record.manifest_id:
        return {}
    try:
        previous = store.get("manifest", record.manifest_id, Manifest)
    except KeyError:
        return {}
    before = {row.path: row for row in previous.entries if row.kind == "file"}
    folder = owner_root / previous.id
    reused: dict[str, tuple[Path, str]] = {}
    for entry in entries:
        old = before.get(entry.path)
        sha = previous.hashes.get(entry.path)
        if (
            entry.kind != "file"
            or old is None
            or not sha
            or not entry.revision
            or old.revision != entry.revision
            or (old.size or 0) != (entry.size or 0)
        ):
            continue
        path = safe_child(folder, entry.path)
        if path.is_file() and not path.is_symlink():
            reused[entry.path] = (path, sha)
    return reused


def materialize(
    store: SourceStore,
    record: SourceRecord,
    adapter: SourceAdapter,
    workspace_root: Path,
    operation: TransferOperation,
    *,
    progress: Callable[[int, int], None] | None = None,
) -> SourceRecord:
    """Stream selected data on the connected CLIO and publish only a complete copy.

    A retry creates a new immutable revision. Failed and cancelled staging trees
    are removed before the operation becomes terminal; previous manifests and
    workspace copies remain available.
    """
    source = record.source
    if operation.selected_paths is not None:
        from clio_agent.gact.storage.downloads import SelectedDownload

        adapter = SelectedDownload(store, record, adapter, operation.selected_paths)
    owner_root = store.root / source.id
    os.makedirs(win_extended_path(owner_root), exist_ok=True)
    stage = owner_root / ("stage-" + operation.id)
    baseline_id = "snapshot_" + uuid.uuid4().hex
    baseline = owner_root / baseline_id
    previous_path = Path(source.local_path) if source.local_path else None
    workspace_stage: Path | None = None
    settled_state: Literal["completed", "cancelled", "failed"] | None = None
    settled_error: str | None = None
    done = 0
    total = 0
    published_bytes = 0
    progress_published_at: float | None = None
    store.update_operation(operation.id, state="running")
    try:
        entries = adapter.entries()
        check_cancel(store, operation.id)
        revision = snapshot_revision(entries)
        total = sum(row.size or 0 for row in entries if row.kind == "file")
        store.update_operation(operation.id, bytes_total=total)
        if progress is not None:
            progress(0, total)
        reused = _unchanged_files(store, record, owner_root, entries)
        fetched = total - sum(int(row.size or 0) for row in entries if row.path in reused)
        required = fetched + (total if not record.download_read_only else 0)
        free = shutil.disk_usage(owner_root).free
        if free < required:
            raise ValueError(
                f"Insufficient capacity: this download needs {required:,} bytes and "
                f"{free:,} are free where downloads are kept (connected_data_status "
                "storage lists each source's bytes); select fewer files or read the "
                "file by range instead"
            )
        if not record.download_read_only and shutil.disk_usage(workspace_root).free < total:
            raise ValueError("Insufficient workspace capacity for the working copy")
        os.mkdir(win_extended_path(stage))
        hashes: dict[str, str] = {}
        seen: set[str] = set()
        check_grant_active(source.provider)
        for entry in entries:
            check_cancel(store, operation.id)
            check_grant_active(source.provider)
            collision_key = entry.path.casefold()
            if collision_key in seen:
                raise ValueError(
                    "The source contains conflicting filenames; select a smaller folder"
                )
            seen.add(collision_key)
            destination = safe_child(stage, entry.path)
            if entry.kind == "directory":
                os.makedirs(win_extended_path(destination), exist_ok=True)
                continue
            os.makedirs(win_extended_path(destination.parent), exist_ok=True)
            if entry.path in reused:  # unchanged since the previous copy: link, no fetch
                previous, sha = reused[entry.path]
                os.link(win_extended_path(previous), win_extended_path(destination))
                hashes[entry.path] = sha
                done += int(entry.size or 0)
                continue
            digest = hashlib.sha256()
            file_bytes = 0
            # Globus reports exact sizes; a truncated or grown read is a failed transfer.
            globus_size = entry.size if source.provider == "globus" else None
            from clio_agent.grants import get_active_remote_grant_session  # noqa: PLC0415

            remote_session = get_active_remote_grant_session()
            unsubscribe_revoke: Callable[[], None] | None = None
            with (
                adapter.open_read(entry) as reader,
                open(win_extended_path(destination), "xb") as writer,
            ):
                if remote_session is not None and remote_session.covers_provider(source.provider):
                    provider_grant_id = remote_session.grant_id_for(source.provider)

                    def _abort_reader(
                        push: object,
                        _expected_id: str = provider_grant_id,
                        _close: Callable[[], object] = reader.close,
                    ) -> None:
                        if getattr(push, "grant_id", None) not in {None, _expected_id}:
                            return
                        try:
                            _close()
                        except Exception:
                            pass

                    unsubscribe_revoke = remote_session.on_revoked(_abort_reader)
                    check_grant_active(source.provider)
                try:
                    while True:
                        check_cancel(store, operation.id)
                        check_grant_active(source.provider)
                        try:
                            chunk = reader.read(1024 * 1024)
                        except Exception:
                            # If the revocation callback closed the stream mid-read,
                            # surface the typed grant_revoked error rather than an IO error.
                            check_grant_active(source.provider)
                            raise
                        if not chunk:
                            check_grant_active(source.provider)
                            break
                        file_bytes += len(chunk)
                        if globus_size is not None and file_bytes > globus_size:
                            raise ValueError(
                                "Source file size changed during transfer; retry the transfer"
                            )
                        writer.write(chunk)
                        digest.update(chunk)
                        done += len(chunk)
                        current_time = monotonic()
                        # First bytes are visible immediately. Subsequent progress
                        # matches the task observer's 5 Hz cadence instead of doing
                        # a synchronous SQLite commit for every small source file.
                        if (
                            progress_published_at is None
                            or current_time - progress_published_at >= 0.2
                        ):
                            store.update_operation(operation.id, bytes_done=done)
                            if progress is not None:
                                progress(done, total)
                            published_bytes = done
                            progress_published_at = current_time
                    writer.flush()
                    os.fsync(writer.fileno())
                finally:
                    if unsubscribe_revoke is not None:
                        unsubscribe_revoke()
            if globus_size is not None and file_bytes != globus_size:
                raise ValueError("Source file was truncated during transfer; retry the transfer")
            hashes[entry.path] = digest.hexdigest()
            if entry.sha256 and hashes[entry.path] != entry.sha256:
                raise ValueError("Source bytes changed during transfer; refresh to try again")
        check_grant_active(source.provider)
        if snapshot_revision(adapter.entries()) != revision:
            raise ValueError(
                "The source changed during transfer; refresh to obtain a consistent copy"
            )
        check_cancel(store, operation.id)
        check_grant_active(source.provider)
        atomic_replace(stage, baseline)
        manifest = Manifest(
            id=baseline_id, source_id=source.id, revision=revision, entries=entries, hashes=hashes
        )
        store.put("manifest", baseline_id, manifest)
        if not record.download_read_only:
            # Stable opaque directory names avoid label renames moving users' files.
            destination = workspace_root / "connected-data" / source.id
            if destination.exists():
                old = store.get("manifest", record.manifest_id or "", Manifest)
                if local_hashes(destination) != old.hashes:
                    raise ValueError(
                        "The working copy has local changes; review them before refreshing"
                    )
            os.makedirs(win_extended_path(destination.parent), exist_ok=True)
            if destination.parent.is_symlink():
                raise ValueError("The connected-data folder must not be a symbolic link")
            workspace_stage = destination.with_name("stage-" + operation.id)
            copytree_extended(baseline, workspace_stage)
            check_cancel(store, operation.id)
            if destination.exists():
                # Retain the old copy in the same filesystem; never imply an atomic
                # multi-directory replacement or discard edits after a failed rename.
                archived = destination.with_name("previous-" + operation.id)
                atomic_replace(destination, archived)
                try:
                    atomic_replace(workspace_stage, destination)
                except OSError:
                    atomic_replace(archived, destination)
                    raise
            else:
                atomic_replace(workspace_stage, destination)
        else:
            destination = baseline
        make_read_only(baseline)
        record.manifest_id = baseline_id
        record.source = source.model_copy(
            update={
                "local_path": str(destination),
                "revision": revision,
                "materialization": "ready",
                "operation_id": operation.id,
            }
        )
        store.put("source", source.id, record)
        settled_state = "completed"
        return record
    except (OSError, ValueError, RuntimeError) as exc:
        settled_state = "cancelled" if isinstance(exc, TransferCancelled) else "failed"
        settled_error = plain_error(exc)
        record.source = source.model_copy(
            update={
                "materialization": "ready"
                if previous_path and previous_path.exists()
                else "failed",
                "operation_id": operation.id,
            }
        )
        store.put("source", source.id, record)
        raise
    finally:
        # Preserve exact byte accounting even if the required cleanup fails.
        # This is progress only; terminal publication still follows cleanup.
        try:
            if done != published_bytes:
                store.update_operation(operation.id, bytes_done=done)
        finally:
            remove_owned_tree(stage, owner_root)
            if workspace_stage is not None:
                remove_owned_tree(workspace_stage, workspace_root / "connected-data")
        # Terminal state acknowledges settled ownership, including staging cleanup.
        # If cleanup raises, leave the operation live for the service's error owner.
        if settled_state == "completed":
            store.update_operation(
                operation.id, state=settled_state, bytes_done=done, manifest_id=baseline_id
            )
        elif settled_state is not None:
            store.update_operation(
                operation.id, state=settled_state, error=settled_error, bytes_done=done
            )
        if progress is not None:
            progress(done, total)


def local_hashes(root: Path) -> dict[str, str]:
    """Hash a working tree without following links or accepting special files."""
    hashes: dict[str, str] = {}
    for directory, names, files in walk(root):
        for name in names + files:
            path = safe_child(root, (Path(directory) / name).relative_to(root).as_posix())
            if os.path.isfile(win_extended_path(path)):
                hashes[path.relative_to(root).as_posix()] = file_hash(path)
            elif not os.path.isdir(win_extended_path(path)):
                raise ValueError("Working copies may contain only regular files and directories")
    return hashes
