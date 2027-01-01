"""Core :class:`Vault` implementation for home and site credential storage and delegation."""

from __future__ import annotations

import builtins
import errno
import hashlib
import json
import logging
import os
import platform
import secrets
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx
from clio_schemas.secret_storage import (
    CredentialLocationInfo,
    CredentialSwarmInfo,
    RevocationOutcome,
    SecretStorePosture,
)
from clio_schemas.vault import (
    VAULT_ENTRY_SCHEMA,
    VAULT_LEASE_SCHEMA,
    VAULT_META_SCHEMA,
    AmbiguousAccount,
    Bearer,
    Bundle,
    Credential,
    CredentialExpired,
    CredentialInfo,
    CredentialMissing,
    DelegatedOrigin,
    Delegation,
    DelegationEntryReport,
    DelegationItemPlan,
    DelegationPlan,
    DelegationProviderSummary,
    ExcludedProviderPlan,
    ExcludedReasonCode,
    MintedOrigin,
    ProbeStatus,
    RecallResult,
    ReceiveReport,
    SignInRequired,
    SignOutResult,
    SiteTargetStatus,
    SwarmOff,
    Upkeep,
    VaultError,
    VaultIdentity,
)

from .catalog import (
    Catalog,
    KindSpec,
    ProviderSpec,
    VaultSettings,
    build_swarm_info,
    default_catalog,
    format_utc_iso,
    refresh_invalidates_old_secret,
    site_upkeep,
)
from .delegate import Carrier, Ledger, credential_secret_digest
from .migrate import VAULT_MIGRATION_RECEIPT, migrate_to_vault
from .mint import get_minter
from .paths_internal import (
    atomic_write_text,
    default_home_vault_dir,
    default_site_vault_dir,
)
from .plain_file import bring_in, left_behind
from .probe import probe_credential
from .renew import get_renewer
from .revoke import revoke_credential
from .signin import SignInFlow
from .signin.device_code import DeviceCodeSignInFlow
from .signin.external import ExternalSignInFlow, GhRunner, read_external_credential
from .signin.loopback_pkce import ChatGPTPlanSignInFlow, LoopbackPkceSignInFlow
from .signin.paste import PasteSignInFlow
from .store import (
    EncryptedFileStore,
    EntryFileStore,
    SecretStoreBlockedError,
    SecretVaultConflictError,
    SecretVaultLockedError,
    VaultStore,
    delete_store_preference,
    effective_policy_mode,
    probe_os_keyring,
    resolve_vault_store,
    store_without_passphrase,
    write_store_preference,
)
from .store.scoping import resolve_home_scope
from .store.windows_acl import ensure_private_dir

logger = logging.getLogger(__name__)

__all__ = [
    "APPROVED_SITES_FILENAME",
    "Vault",
    "get_vault",
    "reset_vault",
]

APPROVED_SITES_FILENAME = "approved_sites.json"
APPROVED_SITES_SCHEMA = "clio.vault.approved_sites/v1"

_UPKEEP_RANK: dict[Upkeep, int] = {
    Upkeep.NOTHING: 0,
    Upkeep.ITSELF: 1,
    Upkeep.SOURCE: 2,
}

_PROCESS_MARGIN_LOCK = threading.Lock()
_PROCESS_MARGIN_PID: int = -1
_PROCESS_MARGIN_FACTOR: float = 1.0


def _process_margin_factor() -> float:
    """Return a per-process jitter factor in ``[1.0, 2.0]`` drawn once per PID."""
    global _PROCESS_MARGIN_PID, _PROCESS_MARGIN_FACTOR
    pid = os.getpid()
    if _PROCESS_MARGIN_PID != pid:
        with _PROCESS_MARGIN_LOCK:
            if _PROCESS_MARGIN_PID != pid:
                _PROCESS_MARGIN_FACTOR = 1.0 + (secrets.randbelow(10_001) / 10_000.0)
                _PROCESS_MARGIN_PID = pid
    return _PROCESS_MARGIN_FACTOR


def _is_readonly_fs_error(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    return exc.errno in {errno.EROFS, errno.EACCES, errno.EPERM}


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except ValueError:
        return None


def _default_host_label() -> str:
    name = platform.node().strip()
    return name or "this-machine"


class Vault:
    """Self-contained token vault operating in either ``home`` or ``site`` role."""

    def __init__(
        self,
        *,
        directory: Path,
        identity: VaultIdentity,
        host_id: str,
        store: VaultStore,
        host_reason: str,
        home_scope: str,
        settings: VaultSettings,
        catalog: Catalog,
        env: Mapping[str, str] | None = None,
        probe_transport: httpx.BaseTransport | None = None,
        renew_transport: httpx.BaseTransport | None = None,
        gh_runner: GhRunner | None = None,
        carrier: Carrier | None = None,
    ) -> None:
        self.directory = directory
        self.identity = identity
        self.host_id = host_id
        self.store = store
        self._host_reason = host_reason
        self._home_scope = home_scope
        self.settings = settings
        self.catalog = catalog
        self._env = env
        self._probe_transport = probe_transport
        self._renew_transport = renew_transport
        self._gh_runner = gh_runner
        self._carrier: Carrier | None = carrier
        self._ledger: Ledger | None = None
        if identity.role == "home":
            try:
                self._ledger = Ledger(directory)
            except OSError as exc:
                if not _is_readonly_fs_error(exc):
                    raise
        self._readonly_mem_entries: dict[str, Credential] = {}
        self._secret_cache: set[str] | None = None
        self._lock = threading.RLock()
        if identity.role == "home":
            self._load_approved_sites_into_settings()

    @property
    def carrier(self) -> Carrier | None:
        return self._carrier

    def set_carrier(self, carrier: Carrier | None) -> None:
        self._carrier = carrier

    @property
    def ledger(self) -> Ledger:
        if self._ledger is None:
            self._ledger = Ledger(self.directory)
        return self._ledger

    def _approved_sites_path(self) -> Path:
        return self.directory / APPROVED_SITES_FILENAME

    def _load_approved_sites_from_disk(self) -> dict[str, set[str]]:
        path = self._approved_sites_path()
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        sites_raw = raw.get("sites")
        if not isinstance(sites_raw, dict):
            return {}
        loaded: dict[str, set[str]] = {}
        for site_id, providers in sites_raw.items():
            sid = str(site_id or "").strip()
            if not sid or not isinstance(providers, list):
                continue
            cleaned = {
                self.catalog.canonical_id(str(p))
                for p in providers
                if isinstance(p, str) and p.strip()
            }
            if cleaned:
                loaded[sid] = cleaned
        return loaded

    def _load_approved_sites_into_settings(self) -> None:
        disk = self._load_approved_sites_from_disk()
        for site_id, providers in disk.items():
            existing = self.settings.approved_site_providers.setdefault(site_id, set())
            existing.update(providers)

    def _save_approved_sites(self) -> None:
        payload = {
            "schema": APPROVED_SITES_SCHEMA,
            "sites": {
                site_id: sorted(providers)
                for site_id, providers in sorted(self.settings.approved_site_providers.items())
                if providers
            },
        }
        try:
            atomic_write_text(
                self._approved_sites_path(),
                json.dumps(payload, indent=2, sort_keys=True) + "\n",
            )
        except OSError as exc:
            if not _is_readonly_fs_error(exc):
                raise

    def approved_sites(self) -> dict[str, set[str]]:
        """Return a snapshot of approved ``(site_id -> {provider_id, ...})`` pairs."""
        with self._lock:
            return {
                site_id: set(providers)
                for site_id, providers in self.settings.approved_site_providers.items()
                if providers
            }

    def record_site_approval(self, site_id: str, providers: Sequence[str]) -> None:
        """Persist non-secret user approval for sharing ``providers`` with ``site_id``."""
        sid = site_id.strip()
        if not sid:
            return
        canonical = {self.catalog.canonical_id(p) for p in providers if p and p.strip()}
        if not canonical:
            return
        with self._lock:
            bucket = self.settings.approved_site_providers.setdefault(sid, set())
            bucket.update(canonical)
            self._save_approved_sites()

    def revoke_site_approval(
        self,
        site_id: str,
        providers: Sequence[str] | None = None,
    ) -> None:
        """Remove the approval to send ``providers`` (or every one) to ``site_id``.

        The next run on that site asks again. Sign-ins already there stay until they are
        taken back (:meth:`recall`).
        """
        sid = site_id.strip()
        if not sid:
            return
        with self._lock:
            if providers is None:
                self.settings.approved_site_providers.pop(sid, None)
            else:
                bucket = self.settings.approved_site_providers.get(sid)
                if bucket is not None:
                    for prov in providers:
                        if prov and prov.strip():
                            bucket.discard(self.catalog.canonical_id(prov))
                    if not bucket:
                        self.settings.approved_site_providers.pop(sid, None)
            self._save_approved_sites()

    def update_settings(self, settings: VaultSettings) -> None:
        """Replace active :class:`VaultSettings` while preserving persisted site approvals."""
        with self._lock:
            merged_approvals = self._load_approved_sites_from_disk()
            for sid, provs in self.settings.approved_site_providers.items():
                merged_approvals.setdefault(sid, set()).update(provs)
            for sid, provs in settings.approved_site_providers.items():
                merged_approvals.setdefault(sid, set()).update(provs)
            settings.approved_site_providers = merged_approvals
            self.settings = settings

    def credential_swarm_info(
        self,
        provider: str,
        *,
        kind: str | None = None,
        account: str | None = None,
        signed_in: bool = True,
    ) -> CredentialSwarmInfo | None:
        """Compute canonical :class:`CredentialSwarmInfo` for one signed-in provider."""
        if not signed_in:
            return None
        spec = self.catalog.require(provider)
        cred: Credential | None = None
        if not self.store.is_locked:
            try:
                candidates = [
                    c
                    for c in self._load_all_credentials()
                    if self.catalog.canonical_id(c.provider) == spec.id
                    and (account is None or c.account == account)
                    and (kind is None or c.kind == kind)
                ]
                if candidates:
                    candidates.sort(key=lambda c: 0 if c.rejected_at is None else 1)
                    cred = candidates[0]
            except (SecretVaultLockedError, SecretStoreBlockedError, OSError):
                cred = None
        if cred is None and not self.store.is_locked:
            try:
                ext = self._find_external_credential(spec, account=account)
                if ext is not None and (kind is None or ext.kind == kind):
                    cred = ext
            except (SecretVaultLockedError, SecretStoreBlockedError, OSError):
                cred = None
        ks = spec.kind_spec(kind or (cred.kind if cred is not None else None))
        return build_swarm_info(spec, ks, cred, self.settings)

    def _write_vault_meta(self) -> None:
        meta_path = self.directory / "vault.json"
        payload = {
            "schema": VAULT_META_SCHEMA,
            "id": self.identity.id,
            "label": self.identity.label,
            "role": self.identity.role,
            "host_id": self.host_id,
            "store": self.store.backend_kind,
            "entry_schema": VAULT_ENTRY_SCHEMA,
        }
        try:
            atomic_write_text(meta_path, json.dumps(payload, indent=2, sort_keys=True))
        except OSError as exc:
            if not _is_readonly_fs_error(exc):
                raise

    @classmethod
    def open(
        cls,
        directory: Path | str,
        *,
        role: Literal["home", "site"] = "home",
        label: str | None = None,
        settings: VaultSettings | None = None,
        catalog: Catalog | None = None,
        env: Mapping[str, str] | None = None,
        store_override: VaultStore | None = None,
        probe_transport: httpx.BaseTransport | None = None,
        renew_transport: httpx.BaseTransport | None = None,
        gh_runner: GhRunner | None = None,
        carrier: Carrier | None = None,
    ) -> Vault:
        """Open (or initialize) a vault directory in ``home`` or ``site`` role."""
        raw_dir = Path(directory).expanduser()
        try:
            vault_dir = ensure_private_dir(raw_dir)
        except OSError as exc:
            if _is_readonly_fs_error(exc) and raw_dir.is_dir():
                vault_dir = raw_dir
            else:
                raise
        cfg = settings or VaultSettings()
        cat = catalog or default_catalog()
        meta_path = vault_dir / "vault.json"

        meta: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
            except (OSError, ValueError):
                meta = {}

        vault_id = str(meta.get("id") or "").strip() or f"{role}-{secrets.token_hex(6)}"
        vault_label = (
            (label or "").strip() or str(meta.get("label") or "").strip() or _default_host_label()
        )
        host_id = str(meta.get("host_id") or "").strip() or f"host-{secrets.token_hex(8)}"
        identity = VaultIdentity(id=vault_id, label=vault_label, role=role)

        scope = resolve_home_scope(config_dir=vault_dir.parent, env=env)
        store = resolve_vault_store(
            vault_dir,
            role=role,
            policy=cfg.policy,
            vault_store=cfg.vault_store,
            home_scope=scope,
            env=env,
            store_override=store_override,
        )

        if (
            not meta_path.is_file()
            or meta.get("id") != vault_id
            or meta.get("role") != role
            or meta.get("host_id") != host_id
            or meta.get("store") != store.backend_kind
            or meta.get("entry_schema") != VAULT_ENTRY_SCHEMA
            or (label and meta.get("label") != vault_label)
        ):
            payload = {
                "schema": VAULT_META_SCHEMA,
                "id": vault_id,
                "label": vault_label,
                "role": role,
                "host_id": host_id,
                "store": store.backend_kind,
                "entry_schema": VAULT_ENTRY_SCHEMA,
            }
            try:
                atomic_write_text(meta_path, json.dumps(payload, indent=2, sort_keys=True))
            except OSError as exc:
                if not _is_readonly_fs_error(exc):
                    raise

        return cls(
            directory=vault_dir,
            identity=identity,
            host_id=host_id,
            store=store,
            host_reason=store.host_reason,
            home_scope=scope.home_scope,
            settings=cfg,
            catalog=cat,
            env=env,
            probe_transport=probe_transport,
            renew_transport=renew_transport,
            gh_runner=gh_runner,
            carrier=carrier,
        )

    # ------------------------------------------------------------------ #
    # Posture, locking, and store switching
    # ------------------------------------------------------------------ #
    def _has_explicit_store_override(self) -> bool:
        source_env = os.environ if self._env is None else self._env
        override = source_env.get("CLIO_SECRET_STORE", "").strip().lower()
        return override in {"keyring", "encrypted_file", "file", "memory"}

    def can_set_up_encrypted_vault(self) -> bool:
        """Return ``True`` if this vault can be upgraded to an encrypted file vault."""
        return (
            self.identity.role == "home"
            and self.store.backend_kind == "owner_file"
            and effective_policy_mode(self.settings.policy) != "os_required"
            and not self.settings.policy_locked
            and not self._has_explicit_store_override()
        )

    def can_turn_off_encrypted_vault(self) -> bool:
        """Whether the person may go back from an encrypted vault to the default store."""
        return (
            self.identity.role == "home"
            and isinstance(self.store, EncryptedFileStore)
            and effective_policy_mode(self.settings.policy) == "os_preferred"
            and not self.settings.policy_locked
            and not self._has_explicit_store_override()
        )

    def posture(self) -> SecretStorePosture:
        """Return the current non-secret storage posture of this vault."""
        return SecretStorePosture(
            active_backend=self.store.backend_kind,
            store_label=self.store.store_label,
            locked=self.store.is_locked,
            policy_mode=effective_policy_mode(self.settings.policy),
            policy_locked=self.settings.policy_locked,
            host_reason=self._host_reason,
            home_scope=self._home_scope,
        )

    def posture_dict(self) -> dict[str, Any]:
        """Return the JSON-serializable posture payload including UI remediation flags."""
        payload = self.posture().model_dump(mode="json")
        payload["can_set_up_encrypted_vault"] = self.can_set_up_encrypted_vault()
        payload["can_turn_off_encrypted_vault"] = self.can_turn_off_encrypted_vault()
        payload["earlier_sign_ins"] = left_behind(self) or ""
        payload["host_platform"] = sys.platform
        return payload

    def _invalidate_secret_cache(self) -> None:
        with self._lock:
            self._secret_cache = None

    def unlock(self, passphrase: str) -> None:
        """Unlock an encrypted file store with ``passphrase``."""
        if not isinstance(self.store, EncryptedFileStore):
            return
        self.store.unlock(passphrase)
        bring_in(self)
        self._invalidate_secret_cache()

    def lock(self) -> None:
        """Lock an encrypted file store, wiping cached plaintext secrets from memory."""
        if isinstance(self.store, EncryptedFileStore):
            self.store.lock()
        self._invalidate_secret_cache()

    def enable_encrypted_store(self, passphrase: str) -> SecretStorePosture:
        """Switch this home vault to a passphrase-encrypted ``vault.v2.enc`` store."""
        if not passphrase:
            raise ValueError("Vault passphrase must be non-empty.")
        with self._lock:
            if self.identity.role != "home":
                raise SecretVaultConflictError(
                    "Encrypted file store is only supported on home vaults."
                )
            if self.store.backend_kind == "os_keyring":
                raise SecretVaultConflictError(
                    "Encrypted file vault is unavailable while the OS secret store is active."
                )
            if self.store.backend_kind == "encrypted_file":
                raise SecretVaultConflictError("Encrypted file vault is already active.")
            if (
                self.store.backend_kind == "policy_blocked"
                or effective_policy_mode(self.settings.policy) == "os_required"
                or self.settings.policy_locked
            ):
                raise SecretVaultConflictError(
                    "Organization policy prevents switching to an encrypted file vault."
                )
            if not isinstance(self.store, EntryFileStore):
                raise SecretVaultConflictError(
                    "Encrypted file vault setup requires an active owner-only file fallback store."
                )
            if self._has_explicit_store_override():
                raise SecretVaultConflictError(
                    "Cannot enable encrypted file vault while CLIO_SECRET_STORE override is set."
                )

            old_store = self.store
            creds = self._load_all_credentials()
            named = {
                name: val
                for name in old_store.list_named_keys()
                if (val := old_store.get_named(name)) is not None
            }

            enc = EncryptedFileStore(
                self.directory,
                host_reason="configured_home_encrypted_file",
            )
            raw_map: dict[str, str] = {}
            index_entries: dict[str, dict[str, Any]] = {}
            for cred in creds:
                raw_map[f"cred/{cred.id}"] = cred.model_dump_json()
                index_entries[cred.id] = self._credential_info(cred).model_dump(mode="json")
            for name, val in named.items():
                raw_map[f"named/{name}"] = val
            enc.initialize_with_entries(
                passphrase,
                raw_map,
                index_infos=index_entries,
                named_keys=sorted(named),
            )
            try:
                write_store_preference(self.directory, "encrypted_file")
            except Exception:
                enc.reset()
                raise
            self.store = enc
            self._host_reason = "configured_home_encrypted_file"
            self._write_vault_meta()
            old_store.purge_all()
            self._invalidate_secret_cache()
            return self.posture()

    def disable_encrypted_store(self) -> SecretStorePosture:
        """Move every secret out of ``vault.v2.enc`` and keep it where CLIO does by default.

        That is the system credential store where there is one, else a file only the person
        can read. The encrypted vault is deleted only once everything in it was moved.

        Raises:
            SecretVaultLockedError: The vault is locked, so nothing in it can be read.
            SecretVaultConflictError: There is no encrypted vault, or the policy or
                ``CLIO_SECRET_STORE`` requires it.
        """
        with self._lock:
            old = self.store
            if not isinstance(old, EncryptedFileStore):
                raise SecretVaultConflictError("This vault is not encrypted.")
            if not self.can_turn_off_encrypted_vault():
                raise SecretVaultConflictError(
                    "The storage policy or CLIO_SECRET_STORE requires the encrypted vault."
                )
            if old.is_locked:
                raise SecretVaultLockedError(
                    "Unlock the encrypted vault before you turn it off, so that what it holds "
                    "can be moved."
                )
            scope = resolve_home_scope(config_dir=self.directory.parent, env=self._env)
            source_env = os.environ if self._env is None else self._env
            new = store_without_passphrase(self.directory, scope, probe_os_keyring(env=source_env))
            creds = self._load_all_credentials()
            named = {
                name: value
                for name in old.list_named_keys()
                if (value := old.get_named(name)) is not None
            }

            def write(store: VaultStore) -> None:
                for cred in creds:
                    info = self._credential_info(cred).model_dump(mode="json")
                    store.put_entry_raw(cred.id, cred.model_dump_json(), info=info)
                for name, value in named.items():
                    store.put_named(name, value)

            try:
                write(new)
            except Exception:
                for cred in creds:
                    new.delete_entry_raw(cred.id)
                for name in named:
                    new.delete_named(name)
                write(old)  # Both stores share one index of what is saved.
                raise
            delete_store_preference(self.directory)
            old.reset(keep_index=True)
            self.store = new
            self._host_reason = new.host_reason
            self._write_vault_meta()
            self._invalidate_secret_cache()
            return self.posture()

    # ------------------------------------------------------------------ #
    # Internal entry, index, lease, and claim helpers
    # ------------------------------------------------------------------ #
    def _load_all_credentials(self) -> builtins.list[Credential]:
        by_id: dict[str, Credential] = {}
        for raw in self.store.list_entry_raws():
            try:
                cred = Credential.model_validate_json(raw)
                by_id[cred.id] = cred
            except Exception:
                logger.debug("Skipping malformed credential entry in %s", self.directory)
        with self._lock:
            for cid, mem_cred in self._readonly_mem_entries.items():
                by_id[cid] = mem_cred
        return list(by_id.values())

    def _get_entry(self, entry_id: str) -> Credential | None:
        with self._lock:
            mem_cred = self._readonly_mem_entries.get(entry_id)
            if mem_cred is not None:
                return mem_cred
        raw = self.store.get_entry_raw(entry_id)
        if raw is None:
            return None
        return Credential.model_validate_json(raw)

    def _lease_dir(self, entry_id: str) -> Path:
        return self.directory / "leases" / _sha256_hex(entry_id)

    def _read_entry_leases(self, entry_id: str) -> builtins.list[dict[str, Any]]:
        ldir = self._lease_dir(entry_id)
        if not ldir.is_dir():
            return []
        leases: builtins.list[dict[str, Any]] = []
        for path in sorted(ldir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw["_path"] = path
                    leases.append(raw)
            except (OSError, ValueError):
                continue
        return leases

    def _live_leases(
        self,
        entry_id: str,
        *,
        now: datetime | None = None,
    ) -> builtins.list[dict[str, Any]]:
        ref_now = now or datetime.now(UTC)
        live: builtins.list[dict[str, Any]] = []
        for lease in self._read_entry_leases(entry_id):
            if lease.get("until_recalled") is True:
                live.append(lease)
                continue
            exp = _parse_iso(str(lease.get("lease_until") or ""))
            if exp is not None and exp > ref_now:
                live.append(lease)
        return live

    def _home_vaults_for_entry(self, entry_id: str) -> tuple[VaultIdentity, ...]:
        vaults: builtins.list[VaultIdentity] = []
        seen_ids: set[str] = set()
        for lease in self._read_entry_leases(entry_id):
            fv = lease.get("from_vault")
            if isinstance(fv, dict):
                try:
                    vi = VaultIdentity.model_validate(fv)
                except Exception:
                    continue
                if vi.id not in seen_ids:
                    seen_ids.add(vi.id)
                    vaults.append(vi)
        return tuple(vaults)

    def _credential_info(
        self,
        cred: Credential,
        *,
        live_leases: builtins.list[dict[str, Any]] | None = None,
    ) -> CredentialInfo:
        spec = self.catalog.require(cred.provider)
        ks = spec.kind_spec(cred.kind)
        swarm = build_swarm_info(spec, ks, cred, self.settings)

        backend = self.store.backend_kind
        store_label = self.store.store_label
        scope_text = cred.id
        if cred.origin.kind == "external":
            if cred.origin.name == "gh_cli":
                backend = "external_cli"
                store_label = "GitHub CLI"
            else:
                backend = "environment"
                store_label = "Environment Variable"
            scope_text = cred.origin.name

        location = CredentialLocationInfo(
            backend=backend,
            store_label=store_label,
            scope=scope_text,
            locked=self.store.is_locked,
            policy_locked=self.settings.policy_locked,
            detail=self._host_reason if backend == "policy_blocked" else "",
            swarm=swarm,
        )

        leased_from: builtins.list[VaultIdentity] = []
        lease_until_str: str | None = None
        if self.identity.role == "site":
            leases = live_leases if live_leases is not None else self._live_leases(cred.id)
            seen_ids: set[str] = set()
            max_exp: datetime | None = None
            any_until_recalled = False
            for lease in leases:
                fv = lease.get("from_vault")
                if isinstance(fv, dict):
                    try:
                        vi = VaultIdentity.model_validate(fv)
                        if vi.id not in seen_ids:
                            seen_ids.add(vi.id)
                            leased_from.append(vi)
                    except Exception:
                        pass
                if lease.get("until_recalled") is True:
                    any_until_recalled = True
                else:
                    exp = _parse_iso(str(lease.get("lease_until") or ""))
                    if exp is not None and (max_exp is None or exp > max_exp):
                        max_exp = exp
            if not any_until_recalled and max_exp is not None:
                lease_until_str = format_utc_iso(max_exp)

        return CredentialInfo(
            id=cred.id,
            provider=cred.provider,
            provider_title=spec.title,
            kind=cred.kind,
            account=cred.account,
            resource=cred.resource,
            upkeep=cred.upkeep,
            expires_at=format_utc_iso(cred.expires_at),
            renew_until=format_utc_iso(cred.renew_until),
            origin=cred.origin,
            rejected_at=format_utc_iso(cred.rejected_at),
            updated_at=format_utc_iso(cred.updated_at) or format_utc_iso(datetime.now(UTC)) or "",
            lease_until=lease_until_str,
            leased_from=leased_from,
            location=location,
        )

    @staticmethod
    def _try_reap_stale_claim(claim_path: Path) -> bool:
        """Atomically claim ownership of a stale ``.claim`` file via rename before unlink."""
        reap_path = claim_path.with_name(f"{claim_path.name}.reap.{secrets.token_hex(8)}")
        try:
            os.rename(claim_path, reap_path)
        except OSError:
            return False
        try:
            reap_path.unlink(missing_ok=True)
        except OSError:
            pass
        return True

    def _try_create_claim_once(self, claim_path: Path) -> bool:
        payload = json.dumps(
            {
                "host": _default_host_label(),
                "pid": os.getpid(),
                "created_at": round(time.time(), 3),
            }
        ).encode("utf-8")
        fd = os.open(str(claim_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, payload + b"\n")
        finally:
            os.close(fd)
        return True

    @staticmethod
    def _release_refresh_claim(claim_path: Path | None) -> None:
        if claim_path is None:
            return
        try:
            claim_path.unlink()
        except FileNotFoundError:
            pass

    def _peer_has_fresh_secret(
        self,
        initial_cred: Credential,
        *,
        min_life: timedelta,
    ) -> Credential | None:
        peer = self._get_entry(initial_cred.id)
        if peer is None or peer.rejected_at is not None:
            return None
        if peer.secret_values() == initial_cred.secret_values():
            return None
        now = datetime.now(UTC)
        if peer.expires_at is None or peer.expires_at > now + min_life:
            return peer
        return None

    def _renew_entry_with_claim(
        self,
        cred: Credential,
        *,
        min_life: timedelta,
        renew_margin: timedelta,
        propagate: bool = True,
    ) -> Credential:
        from clio_schemas.vault import RenewalFailed

        renewal = cred.renewal
        if renewal is None:
            spec = self.catalog.require(cred.provider)
            if self.identity.role == "site":
                raise CredentialExpired(
                    cred.provider,
                    f"Credential for {cred.provider} expired and cannot renew on this site.",
                    account=cred.account,
                    resource=cred.resource,
                    home_vaults=self._home_vaults_for_entry(cred.id),
                )
            raise SignInRequired(
                cred.provider,
                f"Credential for {cred.provider} expired; sign in again.",
                account=cred.account,
                resource=cred.resource,
                manage_url=spec.manage_url,
            )

        claim_timeout_s = renewal.claim_timeout_s
        now_init = datetime.now(UTC)
        still_usable = cred.rejected_at is None and (
            cred.expires_at is None or cred.expires_at > now_init + min_life
        )

        try:
            claims_dir = ensure_private_dir(self.directory / "claims")
        except OSError as exc:
            if _is_readonly_fs_error(exc):
                if renewal.single_use:
                    raise RenewalFailed(
                        cred.provider,
                        "Vault directory is not writable from this node; cannot safely renew "
                        "a single-use credential.",
                        account=cred.account,
                        resource=cred.resource,
                    ) from exc
                renewer = get_renewer(renewal.renewer)
                refreshed = renewer.renew(cred, transport=self._renew_transport)
                with self._lock:
                    self._readonly_mem_entries[cred.id] = refreshed
                return refreshed
            raise

        claim_path = claims_dir / f"{_sha256_hex(cred.id)}.claim"
        deadline = time.monotonic() + float(claim_timeout_s) + 5.0
        acquired_path: Path | None = None
        poll_sleep_s = 0.25

        while acquired_path is None:
            try:
                self._try_create_claim_once(claim_path)
                acquired_path = claim_path
                break
            except FileExistsError:
                try:
                    age = time.time() - claim_path.stat().st_mtime
                except FileNotFoundError:
                    continue
                if age > claim_timeout_s:
                    self._try_reap_stale_claim(claim_path)
                    continue

                # Plan §6.1 step 3: if current secret still satisfies min_life, keep using it.
                if still_usable:
                    return cred

                peer_fresh = self._peer_has_fresh_secret(cred, min_life=min_life)
                if peer_fresh is not None:
                    return peer_fresh

                if time.monotonic() >= deadline:
                    raise RenewalFailed(
                        cred.provider,
                        f"Timed out waiting for peer renewal of {cred.provider}.",
                        account=cred.account,
                        resource=cred.resource,
                    ) from None

                time.sleep(poll_sleep_s)
                poll_sleep_s = min(1.0, poll_sleep_s * 2.0)
                peer_fresh = self._peer_has_fresh_secret(cred, min_life=min_life)
                if peer_fresh is not None:
                    return peer_fresh
            except OSError as exc:
                if _is_readonly_fs_error(exc):
                    if renewal.single_use:
                        raise RenewalFailed(
                            cred.provider,
                            "Vault directory is not writable from this node; cannot safely renew "
                            "a single-use credential.",
                            account=cred.account,
                            resource=cred.resource,
                        ) from exc
                    renewer = get_renewer(renewal.renewer)
                    refreshed = renewer.renew(cred, transport=self._renew_transport)
                    with self._lock:
                        self._readonly_mem_entries[cred.id] = refreshed
                    return refreshed
                raise

        try:
            current = self._get_entry(cred.id) or cred
            now = datetime.now(UTC)
            if (
                current.secret_values() != cred.secret_values()
                and current.rejected_at is None
                and (
                    current.expires_at is None
                    or current.expires_at > now + max(min_life, renew_margin)
                )
            ):
                return current

            if current.renew_until is not None and current.renew_until <= now:
                spec = self.catalog.require(current.provider)
                if self.identity.role == "site":
                    raise CredentialExpired(
                        current.provider,
                        f"Renewal window ended for {current.provider}; sign in on your home computer.",
                        account=current.account,
                        resource=current.resource,
                        home_vaults=self._home_vaults_for_entry(current.id),
                    )
                raise SignInRequired(
                    current.provider,
                    f"Renewal window ended for {current.provider}; sign in again.",
                    account=current.account,
                    resource=current.resource,
                    manage_url=spec.manage_url,
                )

            renewer = get_renewer(
                current.renewal.renewer if current.renewal is not None else renewal.renewer
            )
            try:
                refreshed = renewer.renew(current, transport=self._renew_transport)
            except SignInRequired as exc:
                # Persist rejected_at so Keeper (§7.5 step 6) detects lost single-use sessions.
                try:
                    self.put(current.model_copy(update={"rejected_at": datetime.now(UTC)}))
                except OSError:
                    pass
                if self.identity.role == "site":
                    raise CredentialExpired(
                        current.provider,
                        str(exc),
                        account=current.account,
                        resource=current.resource,
                        home_vaults=self._home_vaults_for_entry(current.id),
                    ) from exc
                raise

            self.put(refreshed)
            with self._lock:
                self._readonly_mem_entries.pop(refreshed.id, None)
        finally:
            self._release_refresh_claim(acquired_path)

        if propagate and self.identity.role == "home":
            refreshed_spec = self.catalog.get(refreshed.provider)
            ks = refreshed_spec.kind_spec(refreshed.kind) if refreshed_spec is not None else None
            if refresh_invalidates_old_secret(ks, refreshed):
                self.propagate_renewed_credential(refreshed)
        return refreshed

    def propagate_renewed_credential(
        self,
        refreshed: Credential,
        *,
        carrier: Carrier | None = None,
        mark_unreachable_on_error: bool = True,
    ) -> builtins.list[Delegation]:
        """Push ``refreshed`` immediately to every active source-upkeep site delegation holding it."""
        if self.identity.role != "home":
            return []

        active_carrier = carrier or self._carrier
        now = datetime.now(UTC)
        now_iso = format_utc_iso(now) or ""
        new_digest = credential_secret_digest(refreshed)
        spec = self.catalog.require(refreshed.provider)
        updated_records: builtins.list[Delegation] = []

        for item in self.ledger.list(include_ended=False):
            if item.state in {"ended", "taking_back"}:
                continue
            lease_dt = _parse_iso(item.lease_until)
            if not item.until_recalled and lease_dt is not None and lease_dt <= now:
                continue
            matching_indices = [
                idx
                for idx, prov in enumerate(item.providers)
                if prov.credential_id == refreshed.id and prov.upkeep == Upkeep.SOURCE
            ]
            if not matching_indices:
                continue

            digests = self.ledger.delivered_digests(item.id)
            site_cred = refreshed.model_copy(
                update={
                    "renewal": None,
                    "upkeep": Upkeep.SOURCE,
                    "origin": DelegatedOrigin(
                        vault_id=self.identity.id,
                        vault_label=self.identity.label,
                    ),
                    "rejected_at": None,
                }
            )
            bundle = Bundle(
                delegation_id=item.id,
                from_vault=self.identity,
                lease_until=lease_dt,
                until_recalled=item.until_recalled,
                entries=[site_cred],
            )

            if active_carrier is None:
                if mark_unreachable_on_error:
                    failed = item.model_copy(
                        update={
                            "state": "needs_home",
                            "needs_home_by": None,
                            "attention_provider": spec.id,
                            "last_error_code": "renewal_push_unreachable",
                            "last_error": (
                                f"Could not reach {item.site_label} to send the renewed "
                                f"{spec.title} sign-in."
                            ),
                            "updated_at": now_iso or item.updated_at,
                        }
                    )
                    self.ledger.save(failed)
                    updated_records.append(failed)
                continue

            try:
                report = active_carrier.send(item.site_id, bundle)
            except Exception:
                if mark_unreachable_on_error:
                    failed = item.model_copy(
                        update={
                            "state": "needs_home",
                            "needs_home_by": None,
                            "attention_provider": spec.id,
                            "last_error_code": "renewal_push_unreachable",
                            "last_error": (
                                f"Could not reach {item.site_label} to send the renewed "
                                f"{spec.title} sign-in."
                            ),
                            "updated_at": now_iso or item.updated_at,
                        }
                    )
                    self.ledger.save(failed)
                    updated_records.append(failed)
                continue

            by_id = {e.id: e for e in report.entries}
            rep = by_id.get(site_cred.id)
            updated_providers = list(item.providers)
            for idx in matching_indices:
                updated_providers[idx] = updated_providers[idx].model_copy(
                    update={
                        "expires_at": (
                            rep.expires_at
                            if rep is not None and rep.expires_at
                            else format_utc_iso(site_cred.expires_at)
                        ),
                        "probe": rep.probe if rep is not None else "ok",
                    }
                )
            digests[refreshed.id] = new_digest
            source_deadlines = [
                dt
                for p in updated_providers
                if p.upkeep == Upkeep.SOURCE and (dt := _parse_iso(p.expires_at)) is not None
            ]
            next_deadline = format_utc_iso(min(source_deadlines)) if source_deadlines else None
            updates: dict[str, Any] = {
                "providers": updated_providers,
                "updated_at": now_iso or item.updated_at,
            }
            if item.attention_provider in {None, spec.id}:
                updates.update(
                    {
                        "state": "working",
                        "needs_home_by": next_deadline,
                        "attention_provider": None,
                        "last_error_code": "",
                        "last_error": "",
                    }
                )
            updated_item = item.model_copy(update=updates)
            self.ledger.save(updated_item, delivered_digests=digests)
            updated_records.append(updated_item)

        return updated_records

    def renew(
        self,
        provider: str,
        *,
        account: str | None = None,
        carrier: Carrier | None = None,
    ) -> Credential:
        """Force immediate renewal of ``provider`` on a home vault and push updated site copies."""
        canonical = self.catalog.canonical_id(provider)
        spec = self.catalog.require(canonical)
        if self.identity.role != "home":
            raise VaultError(
                canonical,
                "Manual credential renewal is only supported on the home vault.",
                code="renewal_failed",
                account=account or "",
                manage_url=spec.manage_url,
            )

        matches: builtins.list[Credential] = [
            cred
            for cred in self._load_all_credentials()
            if self.catalog.canonical_id(cred.provider) == canonical
            and (account is None or cred.account == account)
        ]
        if not matches:
            raise CredentialMissing(
                canonical,
                f"No active credential found for {spec.title}.",
                account=account or "",
                manage_url=spec.manage_url,
            )

        distinct_accounts = sorted({c.account for c in matches})
        if account is None and len(distinct_accounts) > 1:
            default_acct = self.settings.default_account_for(canonical)
            if default_acct and default_acct in distinct_accounts:
                matches = [c for c in matches if c.account == default_acct]
            else:
                raise AmbiguousAccount(
                    canonical,
                    f"Multiple accounts are signed in for {spec.title}; specify an account.",
                    accounts=tuple(distinct_accounts),
                )

        def _renew_sort_key(c: Credential) -> tuple[int, int, int, float]:
            has_renewal = 0 if c.renewal is not None else 1
            rejected_flag = 1 if c.rejected_at is not None else 0
            upkeep_rank = _UPKEEP_RANK.get(c.upkeep, 9)
            exp_ts = c.expires_at.timestamp() if c.expires_at is not None else float("inf")
            return (has_renewal, rejected_flag, upkeep_rank, -exp_ts)

        matches.sort(key=_renew_sort_key)
        chosen = matches[0]
        ks = spec.kind_spec(chosen.kind)
        if not ks.renewer or chosen.renewal is None:
            raise VaultError(
                canonical,
                f"{spec.title} ({chosen.kind}) cannot be renewed automatically.",
                code="renewal_failed",
                account=chosen.account,
                manage_url=spec.manage_url,
            )

        refreshed = self._renew_entry_with_claim(
            chosen,
            min_life=timedelta(0),
            renew_margin=ks.renew_margin,
            propagate=False,
        )
        effective_ks = spec.kind_spec(refreshed.kind)
        if refresh_invalidates_old_secret(effective_ks, refreshed):
            self.propagate_renewed_credential(refreshed, carrier=carrier)
        elif (carrier or self._carrier) is not None:
            self.propagate_renewed_credential(
                refreshed,
                carrier=carrier,
                mark_unreachable_on_error=False,
            )
        return refreshed

    # ------------------------------------------------------------------ #
    # Public credential read / write / list / redaction API
    # ------------------------------------------------------------------ #
    def put(self, credential: Credential) -> None:
        """Persist ``credential`` atomically and update the non-secret index."""
        info = self._credential_info(credential).model_dump(mode="json")
        self.store.put_entry_raw(credential.id, credential.model_dump_json(), info=info)
        self._invalidate_secret_cache()

    def _find_external_credential(
        self,
        spec: ProviderSpec,
        *,
        account: str | None = None,
    ) -> Credential | None:
        for ks in spec.kinds:
            ext = read_external_credential(
                spec,
                ks,
                env=self._env,
                allow_env=self.settings.policy.allow_env_credential_seeding,
                gh_runner=self._gh_runner,
            )
            if ext is not None and (account is None or ext.account == account):
                return ext
        return None

    def get(
        self,
        provider: str,
        *,
        account: str | None = None,
        resource: str | None = None,
        min_life: timedelta = timedelta(0),
    ) -> Credential:
        """Return a valid, ready-to-use :class:`Credential` for ``provider``."""
        canonical = self.catalog.canonical_id(provider)
        spec = self.catalog.require(canonical)
        now = datetime.now(UTC)

        matches: builtins.list[Credential] = []
        # A locked vault still knows whom it has sign-ins for: only those need it unlocked.
        locked_out = self.store.is_locked and not self.list(provider=canonical)
        for cred in () if locked_out else self._load_all_credentials():
            if self.catalog.canonical_id(cred.provider) != canonical:
                continue
            if account is not None and cred.account != account:
                continue
            if resource is not None and cred.resource != resource:
                continue
            if self.identity.role == "site":
                if not self._live_leases(cred.id, now=now):
                    continue
            matches.append(cred)

        if not matches and self.identity.role == "home" and resource is None:
            ext = self._find_external_credential(spec, account=account)
            if ext is not None:
                return ext

        if not matches:
            home_vaults: tuple[VaultIdentity, ...] = ()
            if self.identity.role == "site":
                all_homes: builtins.list[VaultIdentity] = []
                seen_home_ids: set[str] = set()
                for cred in self._load_all_credentials():
                    if self.catalog.canonical_id(cred.provider) == canonical:
                        for hv in self._home_vaults_for_entry(cred.id):
                            if hv.id not in seen_home_ids:
                                seen_home_ids.add(hv.id)
                                all_homes.append(hv)
                home_vaults = tuple(all_homes)
            raise CredentialMissing(
                canonical,
                f"No active credential found for {spec.title}.",
                account=account or "",
                resource=resource,
                home_vaults=home_vaults,
                manage_url=spec.manage_url,
            )

        distinct_accounts = sorted({c.account for c in matches})
        if account is None and len(distinct_accounts) > 1:
            default_acct = self.settings.default_account_for(canonical)
            if default_acct and default_acct in distinct_accounts:
                matches = [c for c in matches if c.account == default_acct]
            else:
                raise AmbiguousAccount(
                    canonical,
                    f"Multiple accounts are signed in for {spec.title}; specify an account.",
                    accounts=tuple(distinct_accounts),
                    resource=resource,
                )

        # Prefer least upkeep (nothing < itself < source), non-rejected, longest-lived.
        def _sort_key(c: Credential) -> tuple[int, int, float]:
            rejected_flag = 1 if c.rejected_at is not None else 0
            upkeep_rank = _UPKEEP_RANK.get(c.upkeep, 9)
            exp_ts = c.expires_at.timestamp() if c.expires_at is not None else float("inf")
            return (rejected_flag, upkeep_rank, -exp_ts)

        matches.sort(key=_sort_key)
        chosen = matches[0]
        ks = spec.kind_spec(chosen.kind)
        margin = (
            timedelta(seconds=chosen.renewal.renew_margin_s)
            if chosen.renewal is not None
            else ks.renew_margin
        )
        jittered_margin = (
            margin * _process_margin_factor() if chosen.upkeep == Upkeep.ITSELF else margin
        )
        hard_deadline = now + min_life
        soft_deadline = now + max(min_life, jittered_margin)

        is_rejected = chosen.rejected_at is not None
        is_hard_expired = chosen.expires_at is not None and chosen.expires_at <= hard_deadline
        needs_soft_renew = chosen.expires_at is not None and chosen.expires_at <= soft_deadline

        if chosen.upkeep == Upkeep.ITSELF:
            if is_rejected or is_hard_expired or needs_soft_renew:
                return self._renew_entry_with_claim(
                    chosen,
                    min_life=min_life,
                    renew_margin=margin,
                )
            return chosen

        if is_rejected or is_hard_expired:
            if self.identity.role == "site":
                raise CredentialExpired(
                    canonical,
                    f"Credential for {spec.title} expired on this site; reconnect from home.",
                    account=chosen.account,
                    resource=chosen.resource,
                    home_vaults=self._home_vaults_for_entry(chosen.id),
                )
            raise SignInRequired(
                canonical,
                f"Credential for {spec.title} is no longer accepted; sign in again.",
                account=chosen.account,
                resource=chosen.resource,
                manage_url=spec.manage_url,
            )

        return chosen

    def rejected(self, credential: Credential) -> None:
        """Mark ``credential`` as upstream-rejected when its secret still matches what is stored."""
        current = self._get_entry(credential.id)
        if current is None:
            return
        if current.secret_values() != credential.secret_values():
            return
        updated = current.model_copy(update={"rejected_at": datetime.now(UTC)})
        self.put(updated)

    def list(
        self,
        *,
        provider: str | None = None,
        include_external: bool = False,
    ) -> builtins.list[CredentialInfo]:
        """List non-secret :class:`CredentialInfo` records without ever touching secret values."""
        target_prov = self.catalog.canonical_id(provider) if provider else None
        infos: builtins.list[CredentialInfo] = []
        seen_providers: set[str] = set()

        indexed = self.store.list_indexed_infos()
        if indexed is not None:
            for raw_info in indexed.values():
                try:
                    info = CredentialInfo.model_validate(raw_info)
                except Exception:
                    continue
                if target_prov and self.catalog.canonical_id(info.provider) != target_prov:
                    continue
                infos.append(info)
                seen_providers.add(self.catalog.canonical_id(info.provider))
        else:
            now = datetime.now(UTC)
            for cred in self._load_all_credentials():
                if target_prov and self.catalog.canonical_id(cred.provider) != target_prov:
                    continue
                live_leases: builtins.list[dict[str, Any]] | None = None
                if self.identity.role == "site":
                    live_leases = self._live_leases(cred.id, now=now)
                    if not live_leases:
                        continue
                infos.append(self._credential_info(cred, live_leases=live_leases))
                seen_providers.add(self.catalog.canonical_id(cred.provider))

        if include_external and self.identity.role == "home":
            specs = (
                [self.catalog.require(target_prov)]
                if target_prov is not None
                else self.catalog.all_providers()
            )
            for spec in specs:
                if spec.id in seen_providers:
                    continue
                ext = self._find_external_credential(spec)
                if ext is not None:
                    infos.append(self._credential_info(ext))

        infos.sort(key=lambda i: (i.provider, i.account, i.resource or "", i.id))
        return infos

    def secret_strings(self) -> set[str]:
        """Return every secret string (>= 6 chars) stored in this vault for log/trace redaction."""
        with self._lock:
            if self._secret_cache is not None:
                return set(self._secret_cache)

            if self.store.is_locked or self.store.backend_kind == "policy_blocked":
                return set()

            values: set[str] = set()
            try:
                for cred in self._load_all_credentials():
                    for val in cred.secret_values():
                        if len(val) >= 6:
                            values.add(val)
                for name in self.store.list_named_keys():
                    raw = self.store.get_named(name)
                    if raw and len(raw) >= 6:
                        values.add(raw)
            except Exception:
                return set()

            self._secret_cache = values
            return set(values)

    # ------------------------------------------------------------------ #
    # Named auxiliary secrets (non-provider keys like relay / hub tokens)
    # ------------------------------------------------------------------ #
    def secret(self, name: str) -> str | None:
        return self.store.get_named(name)

    def set_secret(self, name: str, value: str) -> None:
        self.store.put_named(name, value)
        self._invalidate_secret_cache()

    def delete_secret(self, name: str) -> bool:
        deleted = self.store.delete_named(name)
        if deleted:
            self._invalidate_secret_cache()
        return deleted

    def list_secret_names(self) -> builtins.list[str]:
        return self.store.list_named_keys()

    # ------------------------------------------------------------------ #
    # Sign-in & sign-out
    # ------------------------------------------------------------------ #
    def sign_in(
        self,
        provider: str,
        kind: str | None = None,
        **kwargs: Any,
    ) -> SignInFlow:
        """Create a :class:`SignInFlow` for ``provider`` that persists into this vault."""
        canonical = self.catalog.canonical_id(provider)
        spec = self.catalog.require(canonical)
        ks = spec.kind_spec(kind)

        if ks.sign_in == "chatgpt_plan":
            existing_cid: str | None = None
            existing_id_token: str | None = None
            for cred in self._load_all_credentials():
                if self.catalog.canonical_id(cred.provider) == "codex":
                    existing_cid = cred.metadata.get("issued_client_id") or (
                        cred.renewal.client_id if cred.renewal is not None else None
                    )
                    if isinstance(cred.secret, Bearer):
                        existing_id_token = cred.secret.extra.get("id_token")
                    break
            return ChatGPTPlanSignInFlow(
                host_id=self.host_id,
                issued_client_id=kwargs.pop("issued_client_id", existing_cid),
                id_token_hint=kwargs.pop("id_token_hint", existing_id_token),
                on_complete=self.put,
                **kwargs,
            )

        if ks.sign_in == "external":
            return ExternalSignInFlow(
                provider_spec=spec,
                kind_spec=ks,
                env=self._env,
                allow_env=self.settings.policy.allow_env_credential_seeding,
                gh_runner=self._gh_runner,
                on_complete=self.put,
            )

        if ks.sign_in in {"globus_device", "ndp_device", "github_device", "argonne_globus"}:
            return DeviceCodeSignInFlow(
                provider=canonical,
                kind=ks.kind,
                renewer=ks.renewer or "oauth_refresh",
                single_use=(ks.refresh in {"single_use", "unverified"}),
                refresh_ends_old_secret=(ks.refresh_ends_old_secret == "yes"),
                renew_margin_s=int(ks.renew_margin.total_seconds()),
                on_complete=self.put,
                **kwargs,
            )

        if ks.sign_in == "loopback_pkce":
            return LoopbackPkceSignInFlow(
                provider=canonical,
                kind=ks.kind,
                renewer=ks.renewer or "oauth_refresh",
                single_use=(ks.refresh in {"single_use", "unverified"}),
                refresh_ends_old_secret=(ks.refresh_ends_old_secret == "yes"),
                renew_margin_s=int(ks.renew_margin.total_seconds()),
                on_complete=self.put,
                **kwargs,
            )

        return PasteSignInFlow(
            provider=canonical,
            kind=ks.kind,
            account=str(kwargs.pop("account", "default")),
            resource=kwargs.pop("resource", None),
            on_complete=self.put,
        )

    def sign_out(
        self,
        credential_id: str,
        carrier: Carrier | None = None,
    ) -> SignOutResult:
        """Recall active site delegations, revoke upstream when enabled, and purge locally."""
        cred = self._get_entry(credential_id)
        provider = cred.provider if cred is not None else credential_id.split("/", 1)[0]
        spec = self.catalog.require(provider)
        ks = spec.kind_spec(cred.kind if cred is not None else None)

        recalled_sites: builtins.list[str] = []
        pending_recall_sites: builtins.list[str] = []

        if self.identity.role == "home":
            for item in self.delegations():
                if item.state == "ended":
                    continue
                if not any(p.credential_id == credential_id for p in item.providers):
                    continue
                if carrier is not None:
                    res = self.recall(item.id, carrier)
                    if res.site_reached:
                        recalled_sites.append(item.site_id)
                    else:
                        pending_recall_sites.append(item.site_id)
                else:
                    updated = item.model_copy(
                        update={
                            "state": "taking_back",
                            "updated_at": format_utc_iso(datetime.now(UTC)) or item.updated_at,
                        }
                    )
                    self.ledger.save(updated)
                    pending_recall_sites.append(item.site_id)

        if cred is not None and self.settings.policy.require_revoke_on_signout:
            revocation = revoke_credential(
                cred,
                revoker_name=ks.revoker,
                manage_url=spec.manage_url,
                transport=self._renew_transport,
            )
        else:
            revocation = RevocationOutcome(
                provider=provider,
                status="local_purged_public_client",
                local_purged=True,
                tokens_revoked=0,
                manage_url=spec.manage_url,
                detail="Local credential purged.",
            )

        self.store.delete_entry_raw(credential_id)
        self._invalidate_secret_cache()

        return SignOutResult(
            credential_id=credential_id,
            provider=provider,
            recalled_sites=recalled_sites,
            pending_recall_sites=pending_recall_sites,
            revocation=revocation,
        )

    # ------------------------------------------------------------------ #
    # Home -> Site delegation planning, sending, and recall
    # ------------------------------------------------------------------ #
    def plan(
        self,
        providers: builtins.list[str],
        sites: builtins.list[str],
        lease_until: datetime | None,
        *,
        until_recalled: bool = False,
        carrier: Carrier | None = None,
    ) -> DelegationPlan:
        """Build a dry-run :class:`DelegationPlan` for user approval before sharing."""
        now = datetime.now(UTC)
        effective_lease = lease_until
        effective_until_recalled = until_recalled
        lease_shortened = False
        max_lease_dt: datetime | None = None

        max_ttl = self.settings.policy.max_remote_grant_ttl_s
        if max_ttl is not None:
            max_lease_dt = now + timedelta(seconds=max_ttl)
            if (
                effective_until_recalled
                or effective_lease is None
                or effective_lease > max_lease_dt
            ):
                effective_lease = max_lease_dt
                effective_until_recalled = False
                lease_shortened = True

        if effective_lease is None and not effective_until_recalled:
            effective_lease = now + timedelta(hours=8)

        lease_duration = (
            (effective_lease - now)
            if effective_lease is not None and effective_lease > now
            else None
        )

        site_statuses: builtins.list[SiteTargetStatus] = []
        for site_id in sites:
            if carrier is not None:
                try:
                    site_statuses.append(carrier.where(site_id))
                except Exception as exc:
                    site_statuses.append(
                        SiteTargetStatus(
                            site_id=site_id,
                            site_label=site_id,
                            supported=False,
                            problem_code="unreachable",
                            problem=f"Could not inspect site {site_id}: {exc}",
                        )
                    )
            else:
                site_statuses.append(
                    SiteTargetStatus(site_id=site_id, site_label=site_id, supported=True)
                )

        items: builtins.list[DelegationItemPlan] = []
        excluded: builtins.list[ExcludedProviderPlan] = []
        stored_creds = self._load_all_credentials()

        for raw_prov in providers:
            canonical = self.catalog.canonical_id(raw_prov)
            spec = self.catalog.require(canonical)

            if not self.settings.policy.allow_remote_grant_forwarding:
                swarm = build_swarm_info(spec, spec.kind_spec(), None, self.settings)
                excluded.append(
                    ExcludedProviderPlan(
                        provider=canonical,
                        provider_title=spec.title,
                        reason_code="policy_disabled",
                        reason=swarm.reason
                        or "Organization policy disables sharing credentials with remote sites.",
                        swarm=swarm,
                    )
                )
                continue

            if spec.swarm == "never":
                swarm = build_swarm_info(spec, spec.kind_spec(), None, self.settings)
                reason_code: ExcludedReasonCode = spec.swarm_off_reason_code or "local_only"
                excluded.append(
                    ExcludedProviderPlan(
                        provider=canonical,
                        provider_title=spec.title,
                        reason_code=reason_code,
                        reason=swarm.reason,
                        swarm=swarm,
                    )
                )
                continue

            if not self.settings.provider_swarm_enabled(spec):
                swarm = build_swarm_info(spec, spec.kind_spec(), None, self.settings)
                off_code: ExcludedReasonCode = spec.swarm_off_reason_code or "user_disabled"
                excluded.append(
                    ExcludedProviderPlan(
                        provider=canonical,
                        provider_title=spec.title,
                        reason_code=off_code,
                        reason=swarm.reason,
                        swarm=swarm,
                    )
                )
                continue

            # Gather all candidate credentials for this provider (stored + external).
            candidates = [
                c for c in stored_creds if self.catalog.canonical_id(c.provider) == canonical
            ]
            if not candidates:
                ext = self._find_external_credential(spec)
                if ext is not None:
                    candidates = [ext]
            if not candidates and canonical == "copilot":
                candidates = [
                    c.model_copy(
                        update={
                            "id": f"copilot/{c.account}",
                            "provider": "copilot",
                            "kind": "pat",
                        }
                    )
                    for c in stored_creds
                    if self.catalog.canonical_id(c.provider) == "github" and c.renewal is None
                ]

            if not candidates:
                swarm = build_swarm_info(spec, spec.kind_spec(), None, self.settings)
                excluded.append(
                    ExcludedProviderPlan(
                        provider=canonical,
                        provider_title=spec.title,
                        reason_code="not_signed_in",
                        reason=f"Not signed in to {spec.title} on this computer.",
                        swarm=swarm,
                    )
                )
                continue

            eligible: builtins.list[tuple[Credential, KindSpec, Upkeep]] = []
            disallowed_kind: KindSpec | None = None
            for cand in candidates:
                ks = spec.kind_spec(cand.kind)
                if ks.swarm_disallowed:
                    disallowed_kind = ks
                    continue
                up = site_upkeep(
                    spec,
                    ks,
                    minted=bool(ks.minter),
                    lease_duration=lease_duration,
                )
                eligible.append((cand, ks, up))

            if not eligible:
                ks_bad = disallowed_kind or spec.kind_spec()
                swarm = build_swarm_info(spec, ks_bad, candidates[0], self.settings)
                dis_code: ExcludedReasonCode = ks_bad.swarm_off_reason_code or "github_app_rotation"
                excluded.append(
                    ExcludedProviderPlan(
                        provider=canonical,
                        provider_title=spec.title,
                        reason_code=dis_code,
                        reason=swarm.reason,
                        swarm=swarm,
                    )
                )
                continue

            # Prefer least upkeep (nothing < itself < source), default account when configured.
            default_acct = self.settings.default_account_for(canonical)
            eligible.sort(
                key=lambda pair: (
                    0 if (default_acct and pair[0].account == default_acct) else 1,
                    _UPKEEP_RANK.get(pair[2], 9),
                    0 if pair[0].rejected_at is None else 1,
                )
            )
            chosen, ks, up = eligible[0]
            swarm = build_swarm_info(spec, ks, chosen, self.settings)
            mode: Literal["copy", "mint"] = "mint" if ks.minter else "copy"
            dur = (
                int(ks.minted_max_life.total_seconds())
                if ks.minted_max_life is not None
                else (
                    int(ks.default_access_life.total_seconds())
                    if ks.default_access_life is not None
                    else None
                )
            )
            items.append(
                DelegationItemPlan(
                    provider=canonical,
                    provider_title=spec.title,
                    credential_id=chosen.id,
                    account=chosen.account,
                    kind=chosen.kind,
                    upkeep=up,
                    mode=mode,
                    expires_at=format_utc_iso(chosen.expires_at),
                    renew_until=format_utc_iso(chosen.renew_until),
                    duration_seconds=dur,
                    swarm=swarm,
                )
            )

        primary_site = sites[0] if sites else ""
        ask_mode = (
            self.settings.ask_mode_for_site(primary_site)
            if primary_site
            else self.settings.ask_mode
        )
        requires_approval = True
        if ask_mode == "never":
            requires_approval = False
        elif ask_mode == "once_per_site" and sites:
            item_provs = {i.provider for i in items}
            if all(
                item_provs.issubset(self.settings.approved_site_providers.get(s, set()))
                for s in sites
            ):
                requires_approval = False

        return DelegationPlan(
            plan_id=f"plan-{secrets.token_hex(6)}",
            sites=site_statuses,
            items=items,
            excluded=excluded,
            lease_until=format_utc_iso(effective_lease),
            until_recalled=effective_until_recalled,
            lease_shortened_by_policy=lease_shortened,
            max_lease_until=format_utc_iso(max_lease_dt),
            requires_approval=requires_approval,
            ask_mode=ask_mode,
            suggested_ask_mode="once_per_site" if ask_mode == "every_launch" else ask_mode,
        )

    def delegate(
        self,
        plan: DelegationPlan,
        carrier: Carrier,
        *,
        mint_limits: dict[str, dict[str, Any]] | None = None,
    ) -> builtins.list[Delegation]:
        """Execute an approved :class:`DelegationPlan` against ``carrier`` and record in the ledger."""
        if not self.settings.policy.allow_remote_grant_forwarding:
            raise SwarmOff(
                "vault",
                "Organization policy disables sharing credentials with remote sites.",
            )

        if self._carrier is None:
            self._carrier = carrier

        now = datetime.now(UTC)
        lease_dt = _parse_iso(plan.lease_until)
        results: builtins.list[Delegation] = []

        for site in plan.sites:
            if not site.supported:
                continue

            delegation_id = f"del-{secrets.token_hex(6)}"
            site_entries: builtins.list[Credential] = []
            provider_summaries: builtins.list[DelegationProviderSummary] = []

            for item in plan.items:
                spec = self.catalog.require(item.provider)
                home_cred = self._get_entry(item.credential_id)
                if home_cred is None:
                    home_cred = self._find_external_credential(spec, account=item.account)
                if home_cred is None:
                    raise CredentialMissing(
                        item.provider,
                        f"Credential {item.credential_id!r} is no longer available.",
                        account=item.account,
                    )
                ks = spec.kind_spec(home_cred.kind)

                minted_ref = ""
                if item.mode == "mint" and ks.minter:
                    minter = get_minter(ks.minter)
                    child = minter.mint(
                        home_cred,
                        site_id=site.site_id,
                        label=f"clio-{site.site_label}",
                        expires_at=lease_dt,
                        limits=(mint_limits or {}).get(item.provider),
                        host_id=f"{self.host_id}-{site.site_id}",
                        transport=self._renew_transport,
                    )
                    if isinstance(child.origin, MintedOrigin):
                        minted_ref = child.origin.provider_ref
                    site_entries.append(child)
                    delivered = child
                else:
                    # Copy mode:
                    working = home_cred
                    working_renewal = working.renewal
                    if working_renewal is not None and working.upkeep == Upkeep.ITSELF:
                        if ks.refresh == "reusable":
                            # Proactively renew reusable tokens at home before copying so site starts fresh.
                            try:
                                working = self._renew_entry_with_claim(
                                    working,
                                    min_life=timedelta(0),
                                    renew_margin=timedelta(days=36500),
                                )
                            except Exception:
                                # Best effort: keep current valid token if offline.
                                if working.expires_at is not None and working.expires_at <= now:
                                    raise
                        else:
                            # Single-use / unverified: renew at home only if below renew_margin.
                            margin = timedelta(seconds=working_renewal.renew_margin_s)
                            if working.rejected_at is not None or (
                                working.expires_at is not None
                                and working.expires_at <= now + margin
                            ):
                                working = self._renew_entry_with_claim(
                                    working,
                                    min_life=margin,
                                    renew_margin=margin,
                                )

                    # Strip single-use refresh tokens from site copies.
                    site_renewal = (
                        working.renewal
                        if (item.upkeep == Upkeep.ITSELF and ks.refresh == "reusable")
                        else None
                    )
                    delivered = working.model_copy(
                        update={
                            "renewal": site_renewal,
                            "upkeep": item.upkeep,
                            "origin": DelegatedOrigin(
                                vault_id=self.identity.id,
                                vault_label=self.identity.label,
                            ),
                            "rejected_at": None,
                        }
                    )
                    site_entries.append(delivered)

                provider_summaries.append(
                    DelegationProviderSummary(
                        provider=item.provider,
                        provider_title=item.provider_title,
                        credential_id=delivered.id,
                        account=delivered.account,
                        upkeep=delivered.upkeep,
                        minted_provider_ref=minted_ref,
                        expires_at=format_utc_iso(delivered.expires_at),
                        probe="ok",
                    )
                )

            bundle = Bundle(
                delegation_id=delegation_id,
                from_vault=self.identity,
                lease_until=lease_dt,
                until_recalled=plan.until_recalled,
                entries=site_entries,
            )
            report = carrier.send(site.site_id, bundle)
            by_id = {e.id: e for e in report.entries}

            updated_summaries: builtins.list[DelegationProviderSummary] = []
            for ps in provider_summaries:
                rep = by_id.get(ps.credential_id)
                probe_status: ProbeStatus = rep.probe if rep is not None else "ok"
                updated_summaries.append(
                    ps.model_copy(
                        update={
                            "probe": probe_status,
                            "expires_at": (
                                rep.expires_at
                                if rep is not None and rep.expires_at
                                else ps.expires_at
                            ),
                        }
                    )
                )

            now_iso = format_utc_iso(now) or ""
            record = Delegation(
                id=delegation_id,
                site_id=site.site_id,
                site_label=site.site_label,
                from_vault=self.identity,
                providers=updated_summaries,
                lease_until=plan.lease_until,
                until_recalled=plan.until_recalled,
                state="working",
                created_at=now_iso,
                updated_at=now_iso,
            )
            initial_digests = {entry.id: credential_secret_digest(entry) for entry in site_entries}
            self.ledger.save(record, delivered_digests=initial_digests)
            results.append(record)

        return results

    def recall(self, delegation_id: str, carrier: Carrier) -> RecallResult:
        """Recall ``delegation_id`` from its target site, deleting minted children when unreferenced."""
        record = self.ledger.get(delegation_id)
        if record is None:
            return RecallResult(
                delegation_id=delegation_id,
                site_id="unknown",
                site_reached=False,
                entries_released=0,
                detail="Delegation not found in ledger.",
            )

        site_reached = False
        entries_released = 0
        error_detail = ""
        error_code = ""
        try:
            entries_released = carrier.remove(record.site_id, delegation_id)
            site_reached = True
        except Exception as exc:
            error_code = (
                str(getattr(exc, "reason", None) or getattr(exc, "code", None) or "").strip()
                or "unreachable"
            )
            error_detail = (
                f"Could not reach {record.site_label} yet. CLIO will remove the saved copy "
                "next time that machine is reachable."
            )

        minted_deleted: builtins.list[str] = []
        sessions_revoked: builtins.list[str] = []
        copied_still_valid: builtins.list[str] = []
        manage_urls: dict[str, str] = {}

        now = datetime.now(UTC)
        now_iso = format_utc_iso(now) or record.updated_at

        for ps in record.providers:
            spec = self.catalog.require(ps.provider)
            if spec.manage_url:
                manage_urls[ps.provider] = spec.manage_url
            other_live = [
                d
                for d in self.ledger.active_for_site_parent(record.site_id, ps.credential_id)
                if d.id != delegation_id
            ]
            if ps.minted_provider_ref:
                if ps.provider == "codex":
                    if site_reached:
                        sessions_revoked.append(ps.provider)
                elif not other_live:
                    parent = self._get_entry(ps.credential_id)
                    if parent is None:
                        # Look up any parent credential for this provider that has a minter.
                        for cand in self._load_all_credentials():
                            if self.catalog.canonical_id(cand.provider) == ps.provider:
                                ks = spec.kind_spec(cand.kind)
                                if ks.minter:
                                    parent = cand
                                    break
                    if parent is not None:
                        ks = spec.kind_spec(parent.kind)
                        if ks.minter:
                            try:
                                if get_minter(ks.minter).delete(
                                    parent,
                                    ps.minted_provider_ref,
                                    transport=self._renew_transport,
                                ):
                                    minted_deleted.append(ps.provider)
                            except Exception:
                                copied_still_valid.append(ps.provider)
            else:
                copied_still_valid.append(ps.provider)

        if site_reached:
            updated = record.model_copy(
                update={
                    "state": "ended",
                    "ended_at": now_iso,
                    "updated_at": now_iso,
                    "last_error_code": "",
                    "last_error": "",
                }
            )
        else:
            updated = record.model_copy(
                update={
                    "state": "taking_back",
                    "updated_at": now_iso,
                    "last_error_code": error_code or "unreachable",
                    "last_error": error_detail,
                }
            )
        self.ledger.save(updated)

        return RecallResult(
            delegation_id=delegation_id,
            site_id=record.site_id,
            site_reached=site_reached,
            entries_released=entries_released,
            minted_deleted=minted_deleted,
            sessions_revoked=sessions_revoked,
            copied_still_valid=copied_still_valid,
            manage_urls=manage_urls,
            detail=error_detail,
        )

    def delegations(self) -> builtins.list[Delegation]:
        """List all delegations recorded in the home ledger."""
        return self.ledger.list(include_ended=True)

    # ------------------------------------------------------------------ #
    # Site vault receive, release, and sweep
    # ------------------------------------------------------------------ #
    def receive(self, bundle: Bundle) -> ReceiveReport:
        """Apply an incoming :class:`Bundle` to a site vault, probing each received entry."""
        if bundle.entry_schema != VAULT_ENTRY_SCHEMA:
            raise ValueError(
                f"Unsupported vault bundle entry_schema {bundle.entry_schema!r} "
                f"(expected {VAULT_ENTRY_SCHEMA!r})."
            )

        swept = self.sweep()
        now = datetime.now(UTC)
        now_iso = format_utc_iso(now) or ""
        reports: builtins.list[DelegationEntryReport] = []

        for incoming in bundle.entries:
            ldir = ensure_private_dir(self._lease_dir(incoming.id))
            safe_del = "".join(
                ch if ch.isalnum() or ch in "-_." else "_" for ch in bundle.delegation_id
            )
            lease_payload = {
                "schema": VAULT_LEASE_SCHEMA,
                "delegation_id": bundle.delegation_id,
                "entry_id": incoming.id,
                "from_vault": bundle.from_vault.model_dump(mode="json"),
                "lease_until": format_utc_iso(bundle.lease_until),
                "until_recalled": bundle.until_recalled,
                "received_at": now_iso,
            }
            atomic_write_text(
                ldir / f"{safe_del}.json",
                json.dumps(lease_payload, indent=2, sort_keys=True),
            )

            existing = self._get_entry(incoming.id)
            spec = self.catalog.get(incoming.provider)
            ks = spec.kind_spec(incoming.kind) if spec is not None else None
            keep_existing = False
            if (
                existing is not None
                and existing.rejected_at is None
                and not refresh_invalidates_old_secret(ks, incoming)
                and not refresh_invalidates_old_secret(ks, existing)
            ):
                if existing.expires_at is None and incoming.expires_at is not None:
                    keep_existing = True
                elif (
                    existing.expires_at is not None
                    and incoming.expires_at is not None
                    and existing.expires_at > incoming.expires_at
                ):
                    keep_existing = True

            if keep_existing and existing is not None:
                active = existing
                stored = False
            else:
                self.put(incoming)
                active = incoming
                stored = True

            probe_res = probe_credential(active, transport=self._probe_transport)
            reports.append(
                DelegationEntryReport(
                    id=active.id,
                    provider=active.provider,
                    stored=stored,
                    kept_existing_longer_lived=keep_existing,
                    probe=probe_res.status,
                    http_status=probe_res.http_status,
                    expires_at=format_utc_iso(active.expires_at),
                    detail=probe_res.detail,
                )
            )

        return ReceiveReport(
            delegation_id=bundle.delegation_id,
            site_vault=self.identity,
            swept_count=swept,
            entries=reports,
        )

    def _revoke_and_delete_site_entry(self, entry: Credential) -> None:
        if entry.provider == "codex" and entry.kind == "chatgpt_plan":
            try:
                spec = self.catalog.require("codex")
                revoke_credential(
                    entry,
                    revoker_name="codex_oauth",
                    manage_url=spec.manage_url,
                    transport=self._renew_transport,
                )
            except Exception:
                logger.debug("Best-effort Codex site session revocation failed", exc_info=True)
        self.store.delete_entry_raw(entry.id)
        self._invalidate_secret_cache()

    def release(self, delegation_id: str) -> int:
        """Drop all site leases belonging to ``delegation_id`` and remove orphaned entries."""
        safe_del = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in delegation_id)
        leases_root = self.directory / "leases"
        if leases_root.is_dir():
            for lease_file in list(leases_root.glob(f"*/{safe_del}.json")):
                try:
                    lease_file.unlink()
                except FileNotFoundError:
                    pass
        return self.sweep()

    def sweep(self) -> int:
        """Remove expired lease files and delete any site entries with zero live leases."""
        now = datetime.now(UTC)
        leases_root = self.directory / "leases"
        if leases_root.is_dir():
            for lease_file in list(leases_root.glob("*/*.json")):
                try:
                    raw = json.loads(lease_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(raw, dict) and raw.get("until_recalled") is True:
                    continue
                exp = (
                    _parse_iso(str(raw.get("lease_until") or "")) if isinstance(raw, dict) else None
                )
                if exp is None or exp <= now:
                    try:
                        lease_file.unlink()
                    except FileNotFoundError:
                        pass

        if self.identity.role != "site":
            return 0

        removed = 0
        for cred in self._load_all_credentials():
            if not self._live_leases(cred.id, now=now):
                self._revoke_and_delete_site_entry(cred)
                removed += 1
        return removed


# --------------------------------------------------------------------------- #
# Process-level singleton
# --------------------------------------------------------------------------- #
_SINGLETON_LOCK = threading.RLock()
_SINGLETON_VAULT: Vault | None = None


def get_vault(
    directory: Path | str | None = None,
    *,
    settings: VaultSettings | None = None,
    env: Mapping[str, str] | None = None,
) -> Vault:
    """Return the process-level :class:`Vault` singleton (site when ``CLIO_VAULT_DIR`` is set)."""
    global _SINGLETON_VAULT
    if settings is None and directory is None and _SINGLETON_VAULT is None:
        settings = _governed_settings()
    with _SINGLETON_LOCK:
        if directory is not None:
            return Vault.open(directory, role="home", settings=settings, env=env)
        if _SINGLETON_VAULT is not None:
            return _SINGLETON_VAULT

        source_env = os.environ if env is None else env
        site_env = (source_env.get("CLIO_VAULT_DIR") or "").strip()
        if site_env:
            _SINGLETON_VAULT = Vault.open(
                default_site_vault_dir(env=source_env),
                role="site",
                settings=settings,
                env=source_env,
            )
            return _SINGLETON_VAULT

        home_dir = default_home_vault_dir(env=source_env)
        vault = Vault.open(home_dir, role="home", settings=settings, env=source_env)
        if not (home_dir / VAULT_MIGRATION_RECEIPT).is_file():
            try:
                migrate_to_vault(vault)
            except Exception:
                logger.debug("Automatic one-time vault migration deferred", exc_info=True)
        bring_in(vault)
        _SINGLETON_VAULT = vault
        return vault


def _governed_settings() -> VaultSettings:
    """The settings a vault is opened with: where secrets may be kept is the policy's to say.

    The store is chosen once, as the vault opens, so a rule given later would only be shown.
    """
    from clio_agent.policy.loader import active_secret_storage_policy  # noqa: PLC0415

    policy, locked = active_secret_storage_policy()
    return VaultSettings(policy=policy, policy_locked=locked)


def reset_vault() -> None:
    """Clear the process-level :class:`Vault` singleton (used by tests and reconfiguration)."""
    global _SINGLETON_VAULT
    with _SINGLETON_LOCK:
        _SINGLETON_VAULT = None
