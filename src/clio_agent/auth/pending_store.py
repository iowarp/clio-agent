"""Unified persistent pending sign-in flow store backed by :class:`~clio_agent.vault.Vault`.

Replaces all per-provider in-memory pending flow dicts with one durable store keyed at
``auth-pending/<flow_id>``.

Reads legacy ``storage-pending/<flow_id>`` entries transparently until they expire or
complete, so in-flight sign-ins survive restarts and upgrades.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

from clio_agent.vault import Vault, get_vault

logger = logging.getLogger(__name__)

PENDING_PREFIX = "auth-pending/"
LEGACY_STORAGE_PENDING_PREFIX = "storage-pending/"
DEFAULT_FLOW_TTL_S = 600.0
_NON_SECRET_DELEGATION_KEYS = frozenset(
    {
        "storage_flow_id",
        "mode",
        "already_connected",
        "claude_flow_id",
        "codex_flow_id",
        "mcp_flow_id",
    }
)


def _needs_vault_persistence(secret_state: dict[str, Any]) -> bool:
    """Persist in the OS keyring only when ``secret_state`` holds real secrets."""
    if not secret_state:
        return False
    return any(key not in _NON_SECRET_DELEGATION_KEYS for key in secret_state)


@dataclass(slots=True)
class StoredPendingFlow:
    """Durable pending flow record persisted in the Vault."""

    flow_id: str
    subject_id: str
    method: str
    started_at: float
    expires_at: float
    secret_state: dict[str, Any]
    public_flow: dict[str, Any]
    next_poll_at: float = 0.0

    def is_expired(self, now: float | None = None) -> bool:
        return (now if now is not None else time.time()) >= self.expires_at

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "flow_id": self.flow_id,
            "subject_id": self.subject_id,
            "method": self.method,
            "started_at": self.started_at,
            "expires_at": self.expires_at,
            "secret_state": self.secret_state,
            "public_flow": self.public_flow,
            "next_poll_at": self.next_poll_at,
        }

    @classmethod
    def from_json_dict(cls, data: dict[str, Any]) -> StoredPendingFlow:
        return cls(
            flow_id=str(data.get("flow_id") or ""),
            subject_id=str(data.get("subject_id") or ""),
            method=str(data.get("method") or "redirect_oauth"),
            started_at=float(data.get("started_at") or 0.0),
            expires_at=float(data.get("expires_at") or 0.0),
            secret_state=dict(data.get("secret_state") or {}),
            public_flow=dict(data.get("public_flow") or {}),
            next_poll_at=float(data.get("next_poll_at") or 0.0),
        )


class PendingFlowStore:
    """Durable vault-backed pending flow table (zero plaintext files, restart-safe)."""

    def __init__(self, store: Vault | None = None) -> None:
        self._store = store
        self._ephemeral: dict[str, StoredPendingFlow] = {}
        self._lock = threading.RLock()

    def _vault(self) -> Vault:
        return self._store if self._store is not None else get_vault()

    @staticmethod
    def _key(flow_id: str) -> str:
        return f"{PENDING_PREFIX}{flow_id}"

    @staticmethod
    def _legacy_key(flow_id: str) -> str:
        return f"{LEGACY_STORAGE_PENDING_PREFIX}{flow_id}"

    def _delete_storage_pending(self, vault: Vault, flow_id: str) -> None:
        if not flow_id:
            return
        try:
            from clio_agent.gact.storage import pending_store as storage_pending_store

            storage_pending_store.delete(vault, flow_id)
        except Exception:  # noqa: BLE001
            try:
                vault.delete_secret(self._legacy_key(flow_id))
            except Exception:  # noqa: BLE001
                logger.debug("pending_flow_storage_delete_ignored flow_id=%s", flow_id)

    def save(self, record: StoredPendingFlow) -> None:
        if not _needs_vault_persistence(record.secret_state):
            with self._lock:
                self._ephemeral[record.flow_id] = record
            return
        with self._lock:
            self._ephemeral.pop(record.flow_id, None)
        vault = self._vault()
        payload = json.dumps(record.to_json_dict(), separators=(",", ":"), sort_keys=True)
        vault.set_secret(self._key(record.flow_id), payload)

    def get(self, flow_id: str) -> StoredPendingFlow | None:
        if not flow_id:
            return None
        with self._lock:
            ephemeral = self._ephemeral.get(flow_id)
        if ephemeral is not None:
            if ephemeral.is_expired():
                self.delete(flow_id)
                return None
            return ephemeral
        vault = self._vault()
        try:
            raw = vault.secret(self._key(flow_id))
            from_legacy = False
            if raw is None:
                raw = vault.secret(self._legacy_key(flow_id))
                from_legacy = raw is not None
        except Exception:  # noqa: BLE001
            return None
        if raw is None:
            return None
        try:
            parsed = json.loads(raw)
        except ValueError:
            self.delete(flow_id)
            return None
        if not isinstance(parsed, dict):
            self.delete(flow_id)
            return None
        if from_legacy and "subject_id" not in parsed:
            provider = str(parsed.get("provider") or "unknown")
            record = StoredPendingFlow(
                flow_id=flow_id,
                subject_id=f"storage:{provider}:default",
                method="device_code" if parsed.get("device_code") else "redirect_oauth",
                started_at=float(parsed.get("created_at") or time.time()),
                expires_at=float(parsed.get("expires_at") or (time.time() + DEFAULT_FLOW_TTL_S)),
                secret_state=parsed,
                public_flow={},
            )
        else:
            record = StoredPendingFlow.from_json_dict(parsed)
        if record.is_expired():
            self.delete(flow_id)
            return None
        return record

    def pop(self, flow_id: str) -> StoredPendingFlow | None:
        record = self.get(flow_id)
        if record is not None:
            self.delete(flow_id)
        return record

    def delete(self, flow_id: str) -> None:
        if not flow_id:
            return
        with self._lock:
            ephemeral = self._ephemeral.pop(flow_id, None)
        vault = self._vault()
        storage_flow_id = (
            str(ephemeral.secret_state.get("storage_flow_id") or "")
            if ephemeral is not None
            else ""
        )
        try:
            vault.delete_secret(self._key(flow_id))
        except Exception:  # noqa: BLE001
            logger.debug("pending_flow_delete_ignored key=%s", self._key(flow_id))
        self._delete_storage_pending(vault, flow_id)
        if storage_flow_id and storage_flow_id != flow_id:
            self._delete_storage_pending(vault, storage_flow_id)

    def delete_for_subject(self, subject_id: str) -> int:
        vault = self._vault()
        removed = 0
        ephemeral_matches: list[StoredPendingFlow] = []
        with self._lock:
            for fid, rec in list(self._ephemeral.items()):
                if rec.subject_id == subject_id:
                    ephemeral_matches.append(self._ephemeral.pop(fid))
        for rec in ephemeral_matches:
            removed += 1
            storage_flow_id = str(rec.secret_state.get("storage_flow_id") or "")
            if storage_flow_id:
                self._delete_storage_pending(vault, storage_flow_id)
        try:
            names = vault.list_secret_names()
        except Exception:  # noqa: BLE001
            return removed
        for name in names:
            if not name.startswith(PENDING_PREFIX):
                continue
            try:
                raw = vault.secret(name)
                if not raw:
                    continue
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and parsed.get("subject_id") == subject_id:
                    vault.delete_secret(name)
                    secret_state = parsed.get("secret_state")
                    if isinstance(secret_state, dict):
                        storage_flow_id = str(secret_state.get("storage_flow_id") or "")
                        if storage_flow_id:
                            self._delete_storage_pending(vault, storage_flow_id)
                    removed += 1
            except Exception:  # noqa: BLE001
                pass
        return removed

    def sweep_expired(self, now: float | None = None) -> int:
        """Delete expired pending flow entries."""
        cutoff = now if now is not None else time.time()
        vault = self._vault()
        removed = 0
        expired_ephemeral: list[StoredPendingFlow] = []
        with self._lock:
            for fid, rec in list(self._ephemeral.items()):
                if rec.is_expired(cutoff):
                    expired_ephemeral.append(self._ephemeral.pop(fid))
        for rec in expired_ephemeral:
            removed += 1
            storage_flow_id = str(rec.secret_state.get("storage_flow_id") or "")
            if storage_flow_id:
                self._delete_storage_pending(vault, storage_flow_id)
        try:
            from clio_agent.gact.storage import pending_store as storage_pending_store

            storage_pending_store.purge(vault, now=cutoff)
        except Exception:  # noqa: BLE001
            pass
        try:
            names = vault.list_secret_names()
        except Exception:  # noqa: BLE001
            return removed
        for name in names:
            if not (
                name.startswith(PENDING_PREFIX) or name.startswith(LEGACY_STORAGE_PENDING_PREFIX)
            ):
                continue
            try:
                raw = vault.secret(name)
                if not raw:
                    continue
                parsed = json.loads(raw)
                exp = parsed.get("expires_at") if isinstance(parsed, dict) else None
                if exp is not None and float(exp) <= cutoff:
                    vault.delete_secret(name)
                    removed += 1
            except Exception:  # noqa: BLE001
                pass
        return removed
