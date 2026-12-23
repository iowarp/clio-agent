"""Native Globus collection jobs with durable, idempotent submission and reconciliation."""

from __future__ import annotations

import posixpath
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID

from clio_schemas.connected_resources import SourceCapabilities

from clio_agent.gact.storage.adapters import LocalSource
from clio_agent.gact.storage.globus_consent import GlobusConsentRequired
from clio_agent.gact.storage.globus_destination import GlobusDestination, receiving_destination
from clio_agent.gact.storage.identity import source_submission_identity
from clio_agent.gact.storage.models import FileEntry, SourceRecord, TransferOperation, now
from clio_agent.gact.storage.names import listed_child, resolve_remote
from clio_agent.gact.storage.store import SourceStore
from clio_agent.gact.storage.transfers import materialize, remove_owned_tree


def _wire_payload(value: Any) -> Any:
    """Persist the SDK payload's wire values, excluding its public MISSING sentinel."""
    import globus_sdk  # noqa: PLC0415 - lazy so boot never extracts site-extras

    if isinstance(value, dict):
        return {
            key: _wire_payload(item)
            for key, item in value.items()
            if item is not globus_sdk.MISSING
        }
    if isinstance(value, list):
        return [_wire_payload(item) for item in value if item is not globus_sdk.MISSING]
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _parse_uuid(value: str) -> str | None:
    try:
        return str(UUID(value.strip()))
    except (ValueError, AttributeError):
        return None


def globus_location(root: str, collection_id: str = "") -> tuple[str, str]:
    """Normalize a Globus collection UUID and absolute POSIX collection path.

    Accepts ``configuration.collection_id`` paired with an absolute path, or a
    self-describing ``root`` such as ``globus://<uuid>/path``, ``<uuid>:/path``,
    a Globus File Manager URL (``origin_id`` / ``origin_path``), or ``<uuid>``.
    """
    raw_root = root.strip()
    raw_cid = collection_id.strip()
    parsed_cid = ""
    parsed_path = raw_root
    from_uri = False

    if raw_root.lower().startswith("globus://"):
        parts = urlsplit(raw_root)
        parsed_cid = parts.netloc.strip()
        parsed_path = unquote(parts.path or "/")
        from_uri = True
    elif raw_root.lower().startswith(("https://", "http://")):
        parts = urlsplit(raw_root)
        params = parse_qs(parts.query)
        origin_id = (params.get("origin_id") or [""])[0].strip()
        if origin_id:
            parsed_cid = origin_id
            parsed_path = (params.get("origin_path") or ["/"])[0] or "/"
            from_uri = True
    elif ":" in raw_root and not raw_root.startswith("/"):
        head, tail = raw_root.split(":", 1)
        if _parse_uuid(head) is not None:
            parsed_cid = head.strip()
            tail = tail.strip()
            parsed_path = "/" if not tail else ("/" + tail.lstrip("/"))
            from_uri = True
    elif not raw_cid and raw_root and not raw_root.startswith("/"):
        head, sep, rest = raw_root.partition("/")
        if _parse_uuid(head) is not None:
            parsed_cid = head.strip()
            parsed_path = "/" + rest if sep else "/"
            from_uri = True

    explicit_uuid = _parse_uuid(raw_cid) if raw_cid else None
    if raw_cid and explicit_uuid is None:
        raise ValueError(
            "Provide a valid Globus collection UUID in configuration.collection_id "
            "or root (for example globus://<collection-uuid>/path)"
        )
    parsed_uuid = _parse_uuid(parsed_cid) if parsed_cid else None
    if parsed_cid and parsed_uuid is None:
        raise ValueError(
            "Provide a valid Globus collection UUID in configuration.collection_id "
            "or root (for example globus://<collection-uuid>/path)"
        )
    if explicit_uuid and parsed_uuid and explicit_uuid != parsed_uuid:
        raise ValueError("Globus collection_id does not match the collection UUID in root")

    final_cid = explicit_uuid or parsed_uuid
    if not final_cid:
        raise ValueError(
            "Provide a Globus collection UUID in configuration.collection_id "
            "or root (for example globus://<collection-uuid>/path)"
        )

    if from_uri and not parsed_path:
        parsed_path = "/"
    if "\\" in parsed_path:
        raise ValueError("Select an absolute path within the Globus collection")
    posix_path = PurePosixPath(parsed_path)
    if not posix_path.is_absolute() or ".." in posix_path.parts:
        raise ValueError("Select an absolute path within the Globus collection")
    normalized = posixpath.normpath(parsed_path)
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    return final_cid, normalized


class GlobusStatusUnavailable(RuntimeError):
    """A transient provider response leaves the original job pending observation."""


class GlobusSource:
    """Use Globus to transfer collections; never simulate a mount with polling sync."""

    capabilities = SourceCapabilities(
        search=True,
        native_transfer=True,
        revision_check=True,
        link_folder=True,
        writable_folder=True,
        supported_modes=["read_only", "working_copy", "write_enabled"],
        unavailable_reasons={},
    )

    def __init__(self, record: SourceRecord, token: str, *, client: Any = None) -> None:
        self.record = record
        collection_id, root = globus_location(
            record.source.root, record.configuration.collection_id
        )
        self.collection_id = collection_id
        self.root = root
        if client is not None:
            self.client = client
        else:
            import globus_sdk  # noqa: PLC0415 - lazy so boot never extracts site-extras

            self.client = globus_sdk.TransferClient(
                authorizer=globus_sdk.AccessTokenAuthorizer(token)
            )

    def _names(self, remote: str) -> list[str]:
        """Names directly inside one provider folder, used to resolve listed aliases."""
        return [
            str(row["name"])
            for row in self.client.operation_ls(
                self.collection_id,
                path=posixpath.join(self.root, remote),
            )
        ]

    def entries(
        self,
        *,
        folder: str = "",
        recursive: bool = True,
        progress: Callable[[int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> list[FileEntry]:
        """List a selected folder; only an explicit search traverses its descendants."""
        import globus_sdk  # noqa: PLC0415 - lazy so boot never extracts site-extras

        folder = folder.strip("/")
        if ".." in PurePosixPath(folder).parts or "\\" in folder:
            raise ValueError("Select a folder within this Globus source")
        rows: list[FileEntry] = []
        self.skipped = 0
        try:
            remote_folder = resolve_remote(folder, self._names) if folder else ""
            pending = [(folder, remote_folder)]
            while pending:
                parent, remote_parent = pending.pop()
                offset = 0
                while True:
                    if cancelled is not None and cancelled():
                        raise InterruptedError("Globus folder indexing cancelled")
                    listing = list(
                        self.client.operation_ls(
                            self.collection_id,
                            path=posixpath.join(self.root, remote_parent),
                            limit=1000,
                            offset=offset,
                        )
                    )
                    for metadata in listing:
                        if cancelled is not None and cancelled():
                            raise InterruptedError("Globus folder indexing cancelled")
                        name = str(metadata["name"])
                        child = None if "/" in name else listed_child(parent, remote_parent, name)
                        if child is None:
                            self.skipped += 1
                            continue
                        path, remote = child
                        if metadata["type"] not in {"file", "dir"}:
                            raise ValueError(
                                "Select regular files and folders; collection links are not imported"
                            )
                        kind: Literal["directory", "file"] = (
                            "directory" if metadata["type"] == "dir" else "file"
                        )
                        rows.append(
                            FileEntry(
                                path=path,
                                remote_path=remote,
                                kind=kind,
                                size=int(metadata.get("size", 0)),
                                revision=str(metadata.get("last_modified", "")),
                            )
                        )
                        if len(rows) > 100_000:
                            raise ValueError(
                                "Select a smaller collection folder (limit 100,000 entries)"
                            )
                        if progress is not None:
                            progress(len(rows))
                        if kind == "directory" and recursive:
                            pending.append((path, remote))
                    if len(listing) < 1000:
                        break
                    offset += len(listing)
        except globus_sdk.GlobusAPIError as exc:
            if exc.info.consent_required:
                raise GlobusConsentRequired(exc.info.consent_required.required_scopes) from exc
            raise ValueError(
                "Globus could not list this collection; check sign-in, collection consent and path access"
            ) from exc
        return sorted(rows, key=lambda row: row.path)

    def submit(self, store: SourceStore, operation: TransferOperation) -> TransferOperation:
        """Save a submission ID before sending, so retry cannot create a second native job."""
        operation = store.get("operation", operation.id, TransferOperation)
        if operation.cancel_requested:
            if operation.native_job_id is None and operation.native_request is None:
                operation = store.update_operation(
                    operation.id, state="cancelled", provider_cleanup_confirmed=True
                )
            return operation
        config = self.record.configuration
        if operation.native_request is None:
            receiving, _ = receiving_destination(store)
            if receiving is None and config.destination_collection_id:
                # Older approved sources retain their mapping until the host has one.
                receiving = GlobusDestination(
                    collection_id=config.destination_collection_id,
                    collection_root=config.destination_collection_root,
                    local_root=config.destination_local_root,
                )
            if receiving is None:
                raise ValueError(
                    "Set up Globus receiving storage in this CLIO host's Storage settings, "
                    "then retry. Your sign-in and source are retained."
                )
            receiving.validate_storage(store.root)
            config = config.model_copy(
                update={
                    "destination_collection_id": receiving.collection_id,
                    "destination_collection_root": receiving.collection_root,
                    "destination_local_root": receiving.local_root,
                }
            )
            self.record.configuration = config
            store.put("source", self.record.source.id, self.record)
        UUID(config.destination_collection_id)
        local_root = Path(config.destination_local_root)
        remote_root = PurePosixPath(config.destination_collection_root)
        if not local_root.is_absolute() or not local_root.is_dir() or not remote_root.is_absolute():
            raise ValueError(
                "Configure the destination collection's local and collection root paths on this CLIO"
            )
        owner = store.root / self.record.source.id
        stage = owner / ("native-" + operation.id)
        import globus_sdk  # noqa: PLC0415 - lazy so boot never extracts site-extras

        relative = stage.resolve().relative_to(local_root.resolve()).as_posix()
        destination = str(remote_root / relative)
        try:
            if operation.native_request is None:
                owner.mkdir(parents=True, exist_ok=True)
                self._verify_mapping(owner, str(PurePosixPath(destination).parent))
                submission = str(self.client.get_submission_id()["value"])
                transfer = globus_sdk.TransferData(
                    config.collection_id,
                    config.destination_collection_id,
                    submission_id=submission,
                    label="CLIO " + operation.id,
                    sync_level="checksum",
                    verify_checksum=True,
                    encrypt_data=True,
                    deadline=datetime.now(timezone.utc) + timedelta(hours=4),
                    fail_on_quota_errors=True,
                    skip_source_errors=False,
                    delete_destination_extra=False,
                    notify_on_succeeded=False,
                    notify_on_failed=False,
                    notify_on_inactive=False,
                )
                if operation.selected_paths is None:
                    transfer.add_item(self.record.source.root, destination, recursive=True)
                else:
                    entries = {row.path: row for row in self.entries()}
                    for path in operation.selected_paths:
                        FileEntry(path=path, kind="file")
                        row = entries.get(path)
                        if row is None:
                            raise ValueError("The selected Globus file or folder no longer exists")
                        transfer.add_item(
                            str(PurePosixPath(self.record.source.root) / row.source_path),
                            str(PurePosixPath(destination) / path),
                            recursive=row.kind == "directory",
                        )
                operation = store.update_operation(
                    operation.id,
                    native_request=_wire_payload(transfer),
                    state="running",
                    provider_identity=source_submission_identity(self.record),
                )
            if operation.native_job_id is None:
                operation = store.get("operation", operation.id, TransferOperation)
                if operation.cancel_requested:
                    return operation
                if operation.native_request is None:
                    raise ValueError("The Globus submission receipt is missing")
                result = self.client.submit_transfer(operation.native_request)
                operation = store.update_operation(
                    operation.id, native_job_id=str(result["task_id"]), state="running", error=None
                )
            return operation
        except globus_sdk.GlobusAPIError as exc:
            if exc.info.consent_required:
                raise GlobusConsentRequired(exc.info.consent_required.required_scopes) from exc
            raise ValueError(
                "Globus transfer could not be submitted; retry uses the same submission ID"
            ) from exc

    def _verify_mapping(self, owner: Path, collection_folder: str) -> None:
        """Check a fresh local marker through Globus before sending data to this destination."""
        marker = owner / (".clio-receiving-" + secrets.token_hex(16))
        marker.touch(exist_ok=False)
        try:
            listing = self.client.operation_ls(
                self.record.configuration.destination_collection_id, path=collection_folder
            )
            if not any(
                row.get("name") == marker.name and row.get("type") == "file" for row in listing
            ):
                raise ValueError("The receiving collection does not map to this CLIO's storage")
        finally:
            marker.unlink(missing_ok=True)

    def poll(
        self, store: SourceStore, operation: TransferOperation, workspace_root: Path
    ) -> TransferOperation:
        """Reconcile native truth, publishing inputs only after transfer and local validation."""
        if operation.native_job_id is None:
            operation = self.submit(store, operation)
        return self.poll_existing_job(store, operation, workspace_root)

    def request_cancel_existing(self, operation: TransferOperation) -> None:
        """Request cancellation by the retained job identity without submitting work."""
        if not operation.native_job_id:
            raise ValueError("Provider cancellation requires a verified job identity")
        self.client.cancel_task(operation.native_job_id)

    def poll_existing_job(
        self, store: SourceStore, operation: TransferOperation, workspace_root: Path
    ) -> TransferOperation:
        """Observe/control an existing verified job; provider submission is unreachable."""
        if operation.native_job_id is None:
            raise ValueError("Provider continuation requires a verified Globus job identity")
        if (
            operation.provider_identity is None
            or operation.provider_identity != source_submission_identity(self.record)
        ):
            raise ValueError(
                "Resolved Globus source/destination custody changed; inspect the original job"
            )
        import globus_sdk  # noqa: PLC0415 - lazy so boot never extracts site-extras

        try:
            if operation.cancel_requested:
                self.request_cancel_existing(operation)
            task = self.client.get_task(operation.native_job_id)
            if str(task.get("task_id") or operation.native_job_id) != operation.native_job_id:
                raise ValueError("Globus returned another job identity")
        except globus_sdk.GlobusAPIError as exc:
            if exc.info.consent_required:
                raise GlobusConsentRequired(exc.info.consent_required.required_scopes) from exc
            if exc.http_status in {408, 429, 500, 502, 503, 504}:
                raise GlobusStatusUnavailable(
                    "Globus status is temporarily unavailable; the original job remains pending"
                ) from exc
            raise ValueError(
                "Globus task status is unavailable; no completion or cleanup was assumed"
            ) from exc
        operation = store.get("operation", operation.id, TransferOperation)
        operation = store.update_operation(
            operation.id, bytes_done=int(task.get("bytes_transferred", 0))
        )
        owner = store.root / self.record.source.id
        stage = owner / ("native-" + operation.id)
        if task["status"] == "SUCCEEDED":
            if operation.cancel_requested:
                remove_owned_tree(stage, owner)
                store.update_operation(
                    operation.id,
                    state="cancelled",
                    provider_cleanup_confirmed=True,
                    error="Transfer completed before cancellation; the unexposed local staging copy was removed",
                )
                return store.get("operation", operation.id, TransferOperation)
            # The collection mapping must lead to real files on this CLIO; a
            # successful cloud job alone is not successful local materialization.
            if operation.publication_started_at is not None:
                raise ValueError(
                    "Local publication was already entered; inspect its manifest and files before deliberately continuing"
                )
            store.update_operation(operation.id, publication_started_at=now())
            adapter = LocalSource(str(stage))
            try:
                materialize(store, self.record, adapter, workspace_root, operation)
            finally:
                remove_owned_tree(stage, owner)
                current = store.get("operation", operation.id, TransferOperation)
                if current.state in {"completed", "failed", "cancelled"}:
                    store.update_operation(operation.id, provider_cleanup_confirmed=True)
        elif task["status"] == "FAILED":
            state = "cancelled" if operation.cancel_requested else "failed"
            remove_owned_tree(stage, owner)
            store.update_operation(
                operation.id,
                state=state,
                provider_cleanup_confirmed=True,
                error="Globus transfer cancelled"
                if operation.cancel_requested
                else "Globus transfer failed; inspect the native task before retrying",
            )
        current = store.get("operation", operation.id, TransferOperation)
        if current.state in {"failed", "cancelled"}:
            self.record.source = self.record.source.model_copy(
                update={"materialization": "stale" if self.record.manifest_id else "failed"}
            )
            store.put("source", self.record.source.id, self.record)
        return store.get("operation", operation.id, TransferOperation)
