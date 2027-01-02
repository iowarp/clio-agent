"""Crash-safe persistence for infrastructure owned by one CLIO instance."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from clio_schemas.connected_resources import HostStorageLocations

from clio_agent.gact.infrastructure import saved_ssh_config
from clio_agent.gact.infrastructure.model_registry import ModelAcquisition
from clio_agent.gact.infrastructure.models import (
    LOCAL_TARGET_LABEL_KEY,
    CreateTargetRequest,
    ExternalServiceConnection,
    InfrastructureOperation,
    InfrastructureTarget,
    ServiceRecord,
    UpdateTargetRequest,
    utc_now,
)
from clio_agent.platform_paths import atomic_write_text

_SCHEMA_VERSION = 1
logger = logging.getLogger(__name__)


class InfrastructureStore:
    """Persist targets, services, external connections, and operation receipts."""

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._targets: dict[str, InfrastructureTarget] = {
            "local": InfrastructureTarget(
                id="local",
                label="This CLIO's computer",
                label_key=LOCAL_TARGET_LABEL_KEY,
                kind="local",
                transport_state="connected",
            )
        }
        self._services: dict[str, ServiceRecord] = {}
        self._connections: dict[str, ExternalServiceConnection] = {}
        self._operations: dict[str, InfrastructureOperation] = {}
        self._model_roots: dict[str, list[str]] = {}
        self._model_acquisitions: dict[str, ModelAcquisition] = {}
        self._removed_deployments: dict[str, dict[str, str]] = {}
        self._saved_ssh_text: str | None = None
        #: The stored rows this CLIO cannot read, by table and id.
        self._unread: dict[str, dict[str, Any]] = {}
        #: A newer CLIO keeps the file in a format this one does not know.
        self._read_only = False
        self._load()
        self._interrupt_unfinished_operations()
        self._reset_ssh_transport_state()
        with self._lock:
            self._write_saved_ssh_config()

    def saved_ssh_config_path(self) -> Path | None:
        """The OpenSSH config file of the saved SSH hosts (``None`` for a memory-only store)."""

        return self._path.with_name(saved_ssh_config.FILE_NAME) if self._path else None

    def targets(self) -> list[InfrastructureTarget]:
        """Return every target with the built-in local target first."""

        with self._lock:
            return sorted(
                (row.model_copy(deep=True) for row in self._targets.values()),
                key=lambda row: (row.id != "local", row.label.casefold()),
            )

    def target(self, target_id: str) -> InfrastructureTarget | None:
        """Return one target without exposing the mutable stored instance."""

        with self._lock:
            row = self._targets.get(target_id)
            return row.model_copy(deep=True) if row else None

    def create_target(self, request: CreateTargetRequest) -> InfrastructureTarget:
        """Create one target; SSH metadata is required only for SSH targets."""

        if request.kind == "local":
            raise ValueError("The built-in local target already exists")
        if request.kind == "ssh" and request.ssh is None:
            raise ValueError("SSH targets require OpenSSH route metadata")
        if request.kind != "ssh" and request.ssh is not None:
            raise ValueError("Only SSH targets may contain OpenSSH route metadata")
        target_id = self._next_target_id(request.label)
        row = InfrastructureTarget(id=target_id, **request.model_dump())
        with self._lock:
            self._targets[target_id] = row
            self._flush()
        return row.model_copy(deep=True)

    def delete_target(self, target_id: str) -> None:
        """Delete a non-local target and its owned service records."""

        if target_id == "local":
            raise ValueError("The built-in local target cannot be deleted")
        with self._lock:
            if self._model_roots.get(target_id):
                raise ValueError(
                    "This host owns model storage; keep its connection to manage retained downloads"
                )
            if self._targets.pop(target_id, None) is None:
                raise KeyError(target_id)
            self._services = {
                key: value for key, value in self._services.items() if value.target_id != target_id
            }
            self._flush()

    def update_target(self, target_id: str, request: UpdateTargetRequest) -> InfrastructureTarget:
        """Replace non-secret target metadata while preserving its durable identity."""

        if target_id == "local":
            raise ValueError("The built-in local target cannot be edited")
        if request.kind == "ssh" and request.ssh is None:
            raise ValueError("SSH targets require OpenSSH route metadata")
        if request.kind != "ssh" and request.ssh is not None:
            raise ValueError("Only SSH targets may contain OpenSSH route metadata")
        with self._lock:
            previous = self._targets.get(target_id)
            if previous is None:
                raise KeyError(target_id)
            if previous.ssh != request.ssh and self._model_roots.get(target_id):
                raise ValueError(
                    "Create a new host for a different SSH route; existing model receipts belong to this host"
                )
            row = InfrastructureTarget(
                id=target_id,
                storage=previous.storage,
                created_at=previous.created_at,
                transport_state=(
                    previous.transport_state if previous.ssh == request.ssh else "state_unknown"
                ),
                updated_at=utc_now(),
                **request.model_dump(),
            )
            self._targets[target_id] = row
            if previous.ssh != request.ssh:
                self._services = {
                    key: value
                    for key, value in self._services.items()
                    if value.target_id != target_id
                }
            self._flush()
            return row.model_copy(deep=True)

    def set_storage(self, target_id: str, locations: HostStorageLocations) -> InfrastructureTarget:
        """Persist locations for future deployments without moving existing data."""
        with self._lock:
            previous = self._targets.get(target_id)
            if previous is None:
                raise KeyError(target_id)
            row = previous.model_copy(update={"storage": locations, "updated_at": utc_now()})
            self._targets[target_id] = row
            self._flush()
            return row.model_copy(deep=True)

    def set_transport_state(self, target_id: str, state: str) -> InfrastructureTarget:
        """Update transport state without modifying the target's identity."""

        with self._lock:
            target = self._targets.get(target_id)
            if target is None:
                raise KeyError(target_id)
            updated = target.model_copy(update={"transport_state": state, "updated_at": utc_now()})
            self._targets[target_id] = updated
            self._flush()
            return updated.model_copy(deep=True)

    def service(self, target_id: str, service_id: str) -> ServiceRecord | None:
        """Return the durable record for one service on one target."""

        with self._lock:
            row = self._services.get(f"{target_id}:{service_id}")
            return row.model_copy(deep=True) if row else None

    def put_service(self, record: ServiceRecord) -> ServiceRecord:
        """Create or replace one durable service record."""

        with self._lock:
            updated = record.model_copy(update={"updated_at": utc_now()})
            self._services[updated.id] = updated
            self._flush()
            return updated.model_copy(deep=True)

    def services(self) -> list[ServiceRecord]:
        """Every durable service record, on every target."""

        with self._lock:
            return [row.model_copy(deep=True) for row in self._services.values()]

    def update_service(
        self, target_id: str, service_id: str, **fields: object
    ) -> ServiceRecord | None:
        """Set only ``fields`` on the CURRENT record; ``None`` when it no longer exists.

        Observers (a catalog refresh reconciling state, a connection or
        effective-parameter update) must not write back a whole record they
        read before running remote commands: an operation may have replaced
        its ledger, or an uninstall deleted it, in the meantime.
        """

        with self._lock:
            key = f"{target_id}:{service_id}"
            current = self._services.get(key)
            if current is None:
                return None
            updated = current.model_copy(update={**fields, "updated_at": utc_now()})
            self._services[key] = updated
            self._flush()
            return updated.model_copy(deep=True)

    def delete_service(self, target_id: str, service_id: str) -> None:
        """Remove a service record after a verified uninstall."""

        with self._lock:
            self._services.pop(f"{target_id}:{service_id}", None)
            self._flush()

    def connections(self) -> list[ExternalServiceConnection]:
        """Return connection-only services in stable label order."""

        with self._lock:
            return sorted(
                (row.model_copy(deep=True) for row in self._connections.values()),
                key=lambda row: row.label.casefold(),
            )

    def connection(self, connection_id: str) -> ExternalServiceConnection | None:
        """Return one external connection without exposing stored state."""

        with self._lock:
            row = self._connections.get(connection_id)
            return row.model_copy(deep=True) if row else None

    def put_connection(self, row: ExternalServiceConnection) -> ExternalServiceConnection:
        """Persist a connection-only service."""

        with self._lock:
            self._connections[row.id] = row
            self._flush()
            return row.model_copy(deep=True)

    def delete_connection(self, connection_id: str) -> None:
        """Delete one connection-only record."""

        with self._lock:
            if self._connections.pop(connection_id, None) is None:
                raise KeyError(connection_id)
            self._flush()

    def replace_connection(
        self, previous: ExternalServiceConnection, updated: ExternalServiceConnection
    ) -> ExternalServiceConnection:
        """Commit a probe only if its connection was neither edited nor forgotten meanwhile."""
        with self._lock:
            if self._connections.get(previous.id) != previous or updated.id != previous.id:
                raise ValueError("The connection changed during verification; check it and retry")
            self._connections[updated.id] = updated.model_copy(deep=True)
            self._flush()
            return updated.model_copy(deep=True)

    def operation(self, operation_id: str) -> InfrastructureOperation | None:
        """Return one durable operation receipt."""

        with self._lock:
            row = self._operations.get(operation_id)
            return row.model_copy(deep=True) if row else None

    def register_model_root(self, target_id: str, root: str) -> None:
        """Record ownership before dispatch so timeout/restart can reconcile the same root."""
        with self._lock:
            if target_id not in self._targets:
                raise KeyError(target_id)
            roots = self._model_roots.setdefault(target_id, [])
            if root not in roots:
                roots.append(root)
                self._flush()

    def model_roots(self, target_id: str) -> list[str]:
        """Keep earlier locations discoverable after changing future download destinations."""
        with self._lock:
            return list(self._model_roots.get(target_id, []))

    def model_acquisitions(self, target_id: str | None = None) -> list[ModelAcquisition]:
        """Return observations without implying that a disconnected host was just checked."""
        with self._lock:
            return [
                row.model_copy(deep=True)
                for row in self._model_acquisitions.values()
                if target_id is None or row.target_id == target_id
            ]

    def put_model_acquisition(self, row: ModelAcquisition) -> None:
        """Persist a target-side job independently of controller process lifetime."""
        with self._lock:
            self._model_acquisitions[f"{row.target_id}:{row.id}"] = row.model_copy(deep=True)
            self._flush()

    def note_removed_deployment(self, target_id: str, service_id: str, address: str) -> None:
        """Remember that CLIO uninstalled the model server ``service_id`` on ``target_id``.

        A session still pinned to it is then told so (a typed error) instead of
        failing to connect. Cleared when that service runs again.
        """
        with self._lock:
            self._removed_deployments[f"{target_id}:{service_id}"] = {
                "target_id": target_id,
                "service_id": service_id,
                "address": address,
                "removed_at": datetime.now(timezone.utc).isoformat(),
            }
            self._flush()

    def removed_deployment(self, service_id: str) -> dict[str, str] | None:
        """The uninstalled deployment of ``service_id`` (any target), or ``None``."""
        with self._lock:
            found = next(
                (
                    row
                    for row in self._removed_deployments.values()
                    if row["service_id"] == service_id
                ),
                None,
            )
            return dict(found) if found is not None else None

    def clear_removed_deployment(self, target_id: str, service_id: str) -> None:
        """``service_id`` runs on ``target_id`` again: it is no longer a removed deployment."""
        with self._lock:
            if self._removed_deployments.pop(f"{target_id}:{service_id}", None) is not None:
                self._flush()

    def operations(self) -> list[InfrastructureOperation]:
        """Return durable activity newest first, including interrupted operations."""
        with self._lock:
            return sorted(
                (row.model_copy(deep=True) for row in self._operations.values()),
                key=lambda row: row.created_at,
                reverse=True,
            )

    def put_operation(self, row: InfrastructureOperation) -> InfrastructureOperation:
        """Persist an operation state transition."""

        with self._lock:
            updated = row.model_copy(update={"updated_at": utc_now()})
            self._operations[updated.id] = updated
            self._flush()
            return updated.model_copy(deep=True)

    def _next_target_id(self, label: str) -> str:
        base = (
            "-".join(
                part
                for part in "".join(
                    character.casefold() if character.isalnum() else " " for character in label
                ).split()
                if part
            )
            or "target"
        )
        with self._lock:
            candidate = base
            suffix = 2
            while candidate in self._targets:
                candidate = f"{base}-{suffix}"
                suffix += 1
            return candidate

    def _interrupt_unfinished_operations(self) -> None:
        with self._lock:
            changed = False
            for operation_id, row in tuple(self._operations.items()):
                if row.state not in {"queued", "running"}:
                    continue
                self._operations[operation_id] = row.model_copy(
                    update={
                        "state": "failed",
                        "progress": "Interrupted by CLIO restart; inspect actual service state.",
                        "error": "operation_interrupted",
                        "updated_at": utc_now(),
                        "current_step": None,
                        "steps": [
                            step.model_copy(update={"state": "failed"})
                            if step.state == "running"
                            else step
                            for step in row.steps
                        ],
                    }
                )
                changed = True
            if changed:
                self._flush()

    def _reset_ssh_transport_state(self) -> None:
        """A persisted Desktop byte stream cannot survive a CLIO restart."""

        with self._lock:
            changed = False
            for target_id, row in tuple(self._targets.items()):
                if row.kind != "ssh" or row.transport_state == "state_unknown":
                    continue
                self._targets[target_id] = row.model_copy(
                    update={"transport_state": "state_unknown", "updated_at": utc_now()}
                )
                changed = True
            if changed:
                self._flush()

    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(payload, dict):
            return
        version = payload.get("schema_version")
        if isinstance(version, int) and version > _SCHEMA_VERSION:
            # Not read, so a save would empty it: what changes here is not kept.
            logger.error(
                "computers and services not read reason=stored_by_newer_clio path=%s format=%s: "
                "update CLIO; the file stays as it is",
                *(self._path, version),
            )
            self._read_only = True
            return
        if version != _SCHEMA_VERSION:
            return
        self._load_rows(payload, "targets", InfrastructureTarget, self._targets)
        local_storage = self._targets["local"].storage
        self._targets["local"] = InfrastructureTarget(
            id="local",
            label="This CLIO's computer",
            label_key=LOCAL_TARGET_LABEL_KEY,
            kind="local",
            transport_state="connected",
            storage=local_storage,
        )
        self._load_rows(payload, "services", ServiceRecord, self._services)
        self._load_rows(payload, "connections", ExternalServiceConnection, self._connections)
        self._load_rows(payload, "operations", InfrastructureOperation, self._operations)
        self._load_rows(payload, "model_acquisitions", ModelAcquisition, self._model_acquisitions)
        removed = payload.get("removed_deployments", {})
        if isinstance(removed, dict):
            self._removed_deployments = {
                key: {k: str(v) for k, v in value.items()}
                for key, value in removed.items()
                if isinstance(key, str) and isinstance(value, dict) and "service_id" in value
            }
        roots = payload.get("model_roots", {})
        if isinstance(roots, dict):
            self._model_roots = {
                key: list(value)
                for key, value in roots.items()
                if key in self._targets
                and isinstance(value, list)
                and all(isinstance(root, str) for root in value)
            }
            unread = self._unread.get("targets", {})
            if kept := {key: value for key, value in roots.items() if key in unread}:
                self._unread["model_roots"] = kept

    def _load_rows(
        self, payload: dict[str, Any], table: str, model: type[Any], destination: dict[str, Any]
    ) -> None:
        raw = payload.get(table)
        if not isinstance(raw, dict):
            return
        for key, value in raw.items():
            if not isinstance(key, str) or not isinstance(value, dict):
                continue
            try:
                destination[key] = model.model_validate(value)
            except (TypeError, ValueError) as exc:
                # A newer CLIO's, most often. Every save writes it back as it is.
                logger.warning(
                    "stored row not read reason=row_unreadable table=%s id=%s: %s", table, key, exc
                )
                self._unread.setdefault(table, {})[key] = value

    def _flush(self) -> None:
        if self._path is None or self._read_only:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "schema_version": _SCHEMA_VERSION,
            "targets": {key: value.model_dump(mode="json") for key, value in self._targets.items()},
            "services": {
                key: value.model_dump(mode="json") for key, value in self._services.items()
            },
            "connections": {
                key: value.model_dump(mode="json") for key, value in self._connections.items()
            },
            "operations": {
                key: value.model_dump(mode="json") for key, value in self._operations.items()
            },
            "model_roots": self._model_roots,
            "removed_deployments": self._removed_deployments,
            "model_acquisitions": {
                key: value.model_dump(mode="json")
                for key, value in self._model_acquisitions.items()
            },
        }
        for table, rows in self._unread.items():
            payload[table] = rows | payload[table]
        # Retries while another process (antivirus, an indexer, a monitoring
        # script) holds the file open, then fails typed; never a partial file.
        atomic_write_text(self._path, json.dumps(payload, indent=2, sort_keys=True))
        self._write_saved_ssh_config()

    def _write_saved_ssh_config(self) -> None:
        """Rewrite the saved-hosts OpenSSH file when the SSH hosts it lists changed."""

        path = self.saved_ssh_config_path()
        if path is None:
            return
        ordered = sorted(self._targets.values(), key=lambda row: (row.label.casefold(), row.id))
        text = saved_ssh_config.render(ordered)
        if text == self._saved_ssh_text and path.is_file():
            return
        try:
            saved_ssh_config.write(path, ordered)
        except OSError as exc:  # the hosts are saved; only the readable copy is stale
            logger.warning("saved SSH config not written path=%s error=%r", path, exc)
            return
        self._saved_ssh_text = text
