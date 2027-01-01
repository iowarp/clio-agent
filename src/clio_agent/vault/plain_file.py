"""Sign-ins in the plain files of a vault whose rules no longer allow plain files.

A home vault without a system credential store keeps each secret in a file only the person can
read. When the rules for secrets then ask for a better store (an organization's policy, or
``secrets.mode``), CLIO does not read those files any more. :func:`bring_in` moves what they
hold into the store the vault has, as soon as that store can be written, and removes the files.
Until then they stay as they are, unread, and :func:`left_behind` says so for the person.

A value is never logged, and the receipt names entries only.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from clio_schemas.vault import Credential
from filelock import FileLock

from .catalog import format_utc_iso
from .paths_internal import atomic_write_text
from .store import effective_policy_mode
from .store.entry_files import EntryFileStore

if TYPE_CHECKING:
    from .vault import Vault

logger = logging.getLogger(__name__)

PLAIN_FILE_RECEIPT = "plain_file_receipt.json"


class EarlierSignIns(StrEnum):
    """Why sign-ins are still in plain files that CLIO may not use."""

    #: This computer has no store the rules allow.
    earlier_sign_ins_need_store = "earlier_sign_ins_need_store"
    #: The encrypted vault they would go to is locked, or has no passphrase yet.
    earlier_sign_ins_need_unlock = "earlier_sign_ins_need_unlock"
    #: The store is there, and moving them failed.
    earlier_sign_ins_not_moved = "earlier_sign_ins_not_moved"


def left_behind(vault: Vault) -> EarlierSignIns | None:
    """Why the vault's plain files still hold sign-ins it may not use, or None without any.

    The files are looked for, not opened.
    """
    store = vault.store
    if (
        vault.identity.role != "home"
        or effective_policy_mode(vault.settings.policy) == "os_preferred"
        or store.backend_kind not in ("os_keyring", "encrypted_file", "policy_blocked")
        or not EntryFileStore(vault.directory).files()
    ):
        return None
    if store.backend_kind == "policy_blocked":
        return EarlierSignIns.earlier_sign_ins_need_store
    if store.is_locked:
        return EarlierSignIns.earlier_sign_ins_need_unlock
    return EarlierSignIns.earlier_sign_ins_not_moved


def bring_in(vault: Vault) -> None:
    """Move what the plain files hold into the vault's store, when it can be written now.

    Everything is written and read back before a file is removed. When something fails, what
    this call wrote is taken out again and every file stays. An entry the store has already is
    newer than the file's, and is kept.
    """
    if left_behind(vault) is not EarlierSignIns.earlier_sign_ins_not_moved:
        return
    plain, store = EntryFileStore(vault.directory), vault.store
    with FileLock(str(vault.directory / ".vault-migrate.lock")):
        wrote: list[str] = []
        wrote_named: list[str] = []
        try:
            held = [Credential.model_validate_json(raw) for raw in plain.list_entry_raws()]
            for cred in held:
                if store.get_entry_raw(cred.id) is not None:
                    continue
                wrote.append(cred.id)
                info = vault._credential_info(cred).model_dump(mode="json")  # noqa: SLF001
                store.put_entry_raw(cred.id, cred.model_dump_json(), info=info)
                back = store.get_entry_raw(cred.id)
                if (
                    back is None
                    or Credential.model_validate_json(back).secret_values() != cred.secret_values()
                ):
                    raise RuntimeError("an entry did not read back as written")
            names = plain.list_named_keys()
            if len(held) + len(names) != len(plain.files()):
                raise RuntimeError("a file could not be read")
            for name in names:
                value = plain.get_named(name)
                if value is None or store.get_named(name) is not None:
                    continue
                wrote_named.append(name)
                store.put_named(name, value)
                if store.get_named(name) != value:
                    raise RuntimeError("a named secret did not read back as written")
        except Exception as exc:  # noqa: BLE001 - a file of secrets is removed only after success
            _take_out(vault, wrote, wrote_named)
            # The kind of error alone: a validation error repeats what it read.
            logger.warning(
                "earlier_sign_ins_not_moved dir=%s store=%s error=%s",
                vault.directory,
                store.backend_kind,
                type(exc).__name__,
            )
            return
        plain.purge_all()
        receipt = {
            "schema": "clio.vault.plain_file_receipt/v1",
            "moved_at": format_utc_iso(datetime.now(UTC)),
            "store": store.backend_kind,
            "credentials": sorted(cred.id for cred in held),
            "named_secrets": names,
        }
        atomic_write_text(
            vault.directory / PLAIN_FILE_RECEIPT, json.dumps(receipt, indent=2, sort_keys=True)
        )
    logger.info(
        "earlier_sign_ins_moved store=%s credentials=%d named=%d",
        store.backend_kind,
        len(held),
        len(names),
    )


def _take_out(vault: Vault, entries: list[str], named: list[str]) -> None:
    """Remove what a failed move wrote, as far as the store lets it."""
    for entry_id in entries:
        try:
            vault.store.delete_entry_raw(entry_id)
        except Exception as exc:  # noqa: BLE001 - the files still hold it; go on with the rest
            logger.warning("earlier_sign_ins_rollback error=%s", type(exc).__name__)
    for name in named:
        try:
            vault.store.delete_named(name)
        except Exception as exc:  # noqa: BLE001 - as above
            logger.warning("earlier_sign_ins_rollback error=%s", type(exc).__name__)


__all__ = ["PLAIN_FILE_RECEIPT", "EarlierSignIns", "bring_in", "left_behind"]
