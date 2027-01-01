"""Owner-only per-entry file store for site vaults and headless fallback homes.

Credentials live in ``<dir>/entries/<sha256(entry_id)>.json`` and named secrets
in ``<dir>/named/<sha256(name)>.json``. Writes are atomic (temp file in same
folder + ``os.replace``) with ``0600`` / Windows user-only NTFS DACL. Reads
never acquire a ``FileLock`` and retry briefly on transient rename/NFS races.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any

from clio_schemas.secret_storage import SecretBackendKind

from clio_agent.vault.store.windows_acl import (
    ensure_private_dir,
    read_private_text,
    write_private_text,
)

logger = logging.getLogger(__name__)

__all__ = [
    "OWNER_FILE_LABEL",
    "EntryFileStore",
    "entry_filename_hash",
]

OWNER_FILE_LABEL = "Unencrypted file"
_READ_RETRY_ATTEMPTS = 5
_ESTALE_ERRNO = getattr(errno, "ESTALE", 116)


def entry_filename_hash(identifier: str) -> str:
    """Return the deterministic SHA-256 hex stem for a credential or secret ID."""
    return hashlib.sha256(identifier.encode("utf-8")).hexdigest()


def _read_lock_free(path: Path) -> str | None:
    """Read ``path`` without taking a lock, retrying brief Windows/NFS rename races."""
    for attempt in range(1, _READ_RETRY_ATTEMPTS + 1):
        try:
            return read_private_text(path)
        except FileNotFoundError:
            if attempt >= _READ_RETRY_ATTEMPTS:
                return None
            if not path.exists():
                return None
            time.sleep(0.005 * attempt)
        except PermissionError:
            if attempt >= _READ_RETRY_ATTEMPTS:
                return None
            time.sleep(0.005 * attempt)
        except OSError as exc:
            if exc.errno == _ESTALE_ERRNO and attempt < _READ_RETRY_ATTEMPTS:
                time.sleep(0.005 * attempt)
                continue
            if attempt >= _READ_RETRY_ATTEMPTS and exc.errno == _ESTALE_ERRNO:
                return None
            raise
    return None


class EntryFileStore:
    """Owner-only per-entry JSON file store with lock-free reads and atomic writes."""

    def __init__(self, directory: Path, *, host_reason: str = "") -> None:
        self._dir = directory.expanduser().resolve()
        self._entries_dir = self._dir / "entries"
        self._named_dir = self._dir / "named"
        self._host_reason = host_reason

    @property
    def directory(self) -> Path:
        return self._dir

    @property
    def backend_kind(self) -> SecretBackendKind:
        return "owner_file"

    @property
    def store_label(self) -> str:
        return OWNER_FILE_LABEL

    @property
    def is_locked(self) -> bool:
        return False

    @property
    def host_reason(self) -> str:
        return self._host_reason

    def _entry_path(self, entry_id: str) -> Path:
        return self._entries_dir / f"{entry_filename_hash(entry_id)}.json"

    def _named_path(self, name: str) -> Path:
        return self._named_dir / f"{entry_filename_hash(name)}.json"

    def get_entry_raw(self, entry_id: str) -> str | None:
        return _read_lock_free(self._entry_path(entry_id))

    def put_entry_raw(
        self,
        entry_id: str,
        text: str,
        *,
        info: dict[str, Any] | None = None,
    ) -> None:
        _ = info
        ensure_private_dir(self._dir)
        ensure_private_dir(self._entries_dir)
        write_private_text(self._entry_path(entry_id), text)

    def delete_entry_raw(self, entry_id: str) -> bool:
        path = self._entry_path(entry_id)
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False

    def list_entry_raws(self) -> list[str]:
        if not self._entries_dir.is_dir():
            return []
        raws: list[str] = []
        for path in sorted(self._entries_dir.glob("*.json")):
            if path.name.startswith("."):
                continue
            text = _read_lock_free(path)
            if text is not None:
                raws.append(text)
        return raws

    def list_indexed_infos(self) -> dict[str, dict[str, Any]] | None:
        return None

    def get_named(self, name: str) -> str | None:
        raw = _read_lock_free(self._named_path(name))
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        if isinstance(data, dict) and isinstance(data.get("value"), str):
            return data["value"]
        return None

    def put_named(self, name: str, value: str) -> None:
        if not name:
            raise ValueError("Secret name must be non-empty")
        ensure_private_dir(self._dir)
        ensure_private_dir(self._named_dir)
        payload = json.dumps({"name": name, "value": value}, separators=(",", ":"))
        write_private_text(self._named_path(name), payload)

    def delete_named(self, name: str) -> bool:
        path = self._named_path(name)
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False

    def list_named_keys(self) -> list[str]:
        if not self._named_dir.is_dir():
            return []
        names: list[str] = []
        for path in sorted(self._named_dir.glob("*.json")):
            if path.name.startswith("."):
                continue
            raw = _read_lock_free(path)
            if raw is None:
                continue
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if isinstance(data, dict) and isinstance(data.get("name"), str):
                names.append(data["name"])
        return sorted(set(names))

    def unlock(self, passphrase: str) -> None:
        _ = passphrase

    def lock(self) -> None:
        return None

    def files(self) -> list[Path]:
        """The files that hold a credential or a named secret (none is opened)."""
        return [
            path
            for folder in (self._entries_dir, self._named_dir)
            for path in folder.glob("*.json")
        ]

    def purge_all(self) -> None:
        """Delete all per-entry and named JSON files and remove empty directories."""
        for directory in (self._entries_dir, self._named_dir):
            if not directory.is_dir():
                continue
            for path in list(directory.glob("*.json")):
                path.unlink(missing_ok=True)
            try:
                directory.rmdir()
            except OSError:
                pass
