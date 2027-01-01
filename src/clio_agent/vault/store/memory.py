"""In-memory and fail-closed policy-blocked vault stores."""

from __future__ import annotations

import threading
from typing import Any

from clio_schemas.secret_storage import SecretBackendKind

__all__ = [
    "MEMORY_LABEL",
    "POLICY_BLOCKED_LABEL",
    "MemoryStore",
    "PolicyBlockedStore",
    "SecretStoreBlockedError",
]

MEMORY_LABEL = "Memory Only"
POLICY_BLOCKED_LABEL = "Blocked by Organization Policy"


class SecretStoreBlockedError(RuntimeError):
    """Raised when managed policy blocks all available secret storage backends."""

    def __init__(self, reason: str, *, message: str | None = None) -> None:
        self.reason = reason
        super().__init__(
            message
            or f"Secret storage blocked by organization policy ({reason}). "
            "An unlocked OS credential store is required on this host."
        )


class MemoryStore:
    """Ephemeral in-memory vault store for tests and ``CLIO_SECRET_STORE=memory``."""

    def __init__(self, *, host_reason: str = "configured_memory_backend") -> None:
        self._entries: dict[str, str] = {}
        self._named: dict[str, str] = {}
        self._lock = threading.RLock()
        self._host_reason = host_reason

    @property
    def backend_kind(self) -> SecretBackendKind:
        return "memory"

    @property
    def store_label(self) -> str:
        return MEMORY_LABEL

    @property
    def is_locked(self) -> bool:
        return False

    @property
    def host_reason(self) -> str:
        return self._host_reason

    def get_entry_raw(self, entry_id: str) -> str | None:
        with self._lock:
            return self._entries.get(entry_id)

    def put_entry_raw(
        self,
        entry_id: str,
        text: str,
        *,
        info: dict[str, Any] | None = None,
    ) -> None:
        _ = info
        with self._lock:
            self._entries[entry_id] = text

    def delete_entry_raw(self, entry_id: str) -> bool:
        with self._lock:
            return self._entries.pop(entry_id, None) is not None

    def list_entry_raws(self) -> list[str]:
        with self._lock:
            return [self._entries[k] for k in sorted(self._entries)]

    def list_indexed_infos(self) -> dict[str, dict[str, Any]] | None:
        return None

    def get_named(self, name: str) -> str | None:
        with self._lock:
            return self._named.get(name)

    def put_named(self, name: str, value: str) -> None:
        if not name:
            raise ValueError("Secret name must be non-empty")
        with self._lock:
            self._named[name] = value

    def delete_named(self, name: str) -> bool:
        with self._lock:
            return self._named.pop(name, None) is not None

    def list_named_keys(self) -> list[str]:
        with self._lock:
            return sorted(self._named.keys())

    def unlock(self, passphrase: str) -> None:
        _ = passphrase

    def lock(self) -> None:
        return None


class PolicyBlockedStore:
    """Fail-closed store returned when managed policy forbids all available stores.

    It holds nothing, so a read finds nothing; only saving a secret is refused.
    """

    def __init__(self, *, reason: str) -> None:
        self._reason = reason

    @property
    def backend_kind(self) -> SecretBackendKind:
        return "policy_blocked"

    @property
    def store_label(self) -> str:
        return POLICY_BLOCKED_LABEL

    @property
    def is_locked(self) -> bool:
        return False

    @property
    def host_reason(self) -> str:
        return self._reason

    def get_entry_raw(self, entry_id: str) -> str | None:
        _ = entry_id
        return None

    def put_entry_raw(
        self,
        entry_id: str,
        text: str,
        *,
        info: dict[str, Any] | None = None,
    ) -> None:
        _ = (entry_id, text, info)
        raise SecretStoreBlockedError(self._reason)

    def delete_entry_raw(self, entry_id: str) -> bool:
        _ = entry_id
        raise SecretStoreBlockedError(self._reason)

    def list_entry_raws(self) -> list[str]:
        return []

    def list_indexed_infos(self) -> dict[str, dict[str, Any]] | None:
        return {}

    def get_named(self, name: str) -> str | None:
        _ = name
        return None

    def put_named(self, name: str, value: str) -> None:
        _ = (name, value)
        raise SecretStoreBlockedError(self._reason)

    def delete_named(self, name: str) -> bool:
        _ = name
        raise SecretStoreBlockedError(self._reason)

    def list_named_keys(self) -> list[str]:
        return []

    def unlock(self, passphrase: str) -> None:
        _ = passphrase
        raise SecretStoreBlockedError(self._reason)

    def lock(self) -> None:
        return None
