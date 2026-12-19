"""Trusted storage sign-in. Credentials never enter source records or agent tool results."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
from clio_schemas.connected_resources import ConnectedSource, ResourceOwner, SourceCapabilities
from clio_schemas.secret_storage import CredentialLocationInfo

from clio_agent import paths
from clio_agent.gact.storage import github_oauth, ndp_oauth, oauth_application, pending_store
from clio_agent.gact.storage.accounts import (
    Entries,
    account_for,
    migrate_accounts,
    owned_by,
    source_binding,
    usable,
)
from clio_agent.gact.storage.declared_scopes import (
    declared_scopes,
    globus_scope_tokens,
    grant_rows,
    lacks_declared_scopes,
    with_scopes,
)
from clio_agent.gact.storage.globus_consent import TRANSFER_SCOPE, collection_scopes
from clio_agent.gact.storage.models import SftpCredentials, SourceRecord
from clio_agent.gact.storage.oauth_application import OAuthApplication, PendingSignIn, application
from clio_agent.gact.storage.oauth_return import StorageOAuthReturn
from clio_agent.secrets import (
    RevocationOutcome,
    SecretStore,
    SecretStoreBlockedError,
    SecretVaultLockedError,
    get_secret_store,
    migrate_legacy_secrets,
    revoke_provider_tokens,
)

#: Lifetime reported for a grant with no expiry (a GitHub OAuth ``gho_`` token). It
#: must stay well above any consumer's minimum (the Copilot runtime requires more
#: than an hour) while still making a consumer re-read the vault periodically.
NON_EXPIRING_TOKEN_LIFETIME_S = 8 * 3600

_OAUTH_PREFIX = "storage-oauth/"
_BINDING_PREFIX = "storage-binding/"
_SFTP_PREFIX = "storage-sftp/"


def _is_account_entry(key: str, entry: dict[str, Any]) -> bool:
    return (
        entry.get("kind") == "account"
        or key.startswith("account_")
        or isinstance(entry.get("tokens"), dict)
        or "access_token" in entry
        or "refresh_token" in entry
    )


def _entry_expires_at(entry: dict[str, Any]) -> float | None:
    tokens = entry.get("tokens")
    if isinstance(tokens, dict):
        if tokens.get("non_expiring"):
            return None
        exp = tokens.get("expires_at")
        if isinstance(exp, (int, float)):
            return float(exp)
    exp = entry.get("expires_at")
    return float(exp) if isinstance(exp, (int, float)) else None


class StorageAuth:
    """Browser-flow owner with sanitized status and a separate private ``SecretStore``."""

    def __init__(self, path: Path) -> None:
        self.private_root = path.parent
        self._legacy_path = path
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._isolated_store: SecretStore | None = None
        self._pending: dict[str, PendingSignIn] = {}
        self._exchanging: dict[str, PendingSignIn] = {}
        self._sftp_credentials: dict[str, tuple[dict[str, object], SftpCredentials]] = {}
        self._lock = threading.RLock()
        #: Called (no arguments) after an account grant is saved or forgotten; it must
        #: only hand work off. The account grant files (HS4) follow it.
        self.on_change: Callable[[], None] | None = None

    def secret_store(self) -> SecretStore:
        """Return the active :class:`SecretStore` for this ``StorageAuth`` instance."""
        try:
            default_dir = paths.secret_store_dir().resolve()
        except paths.HomeDirectoryUnavailable:
            default_dir = None
        if default_dir is not None and self.private_root.resolve() == default_dir:
            store = get_secret_store()
        else:
            if self._isolated_store is None:
                self._isolated_store = SecretStore(
                    secret_dir=self.private_root,
                    override="file",
                )
            store = self._isolated_store
        if self._legacy_path.is_file():
            migrate_legacy_secrets(store, config_dir=self.private_root.parent)
        return store

    def _read_entries_raw(
        self,
        *,
        min_ttl_s: int = 0,
        resource_server: str | None = None,
    ) -> Entries:
        store = self.secret_store()
        entries: Entries = {}
        for scope_key, meta in store.list_metadata(_BINDING_PREFIX).items():
            entry_key = scope_key[len(_BINDING_PREFIX) :]
            if entry_key and isinstance(meta.extra, dict):
                binding = dict(meta.extra)
                if meta.provider and "provider" not in binding:
                    binding["provider"] = meta.provider
                if meta.account_id and "account_id" not in binding:
                    binding["account_id"] = meta.account_id
                entries[entry_key] = binding
        from clio_agent.grants import get_local_issuer  # noqa: PLC0415

        issuer = get_local_issuer(store)
        for scope_key in store.list_metadata(_OAUTH_PREFIX):
            parts = scope_key.split("/", 2)
            provider = parts[1] if len(parts) >= 2 and parts[1] else "unknown"
            entry_key = parts[2] if len(parts) == 3 else scope_key[len(_OAUTH_PREFIX) :]
            catalog_id = provider if issuer.catalog.has(provider) else "mcp"
            try:
                raw = issuer.acquire_local_secret(
                    catalog_id,
                    secret_key=scope_key,
                    resource=f"{provider}:{entry_key}",
                    min_ttl_s=min_ttl_s,
                    resource_server=resource_server,
                )
            except (SecretStoreBlockedError, SecretVaultLockedError):
                continue
            if not raw:
                continue
            try:
                loaded = json.loads(raw)
            except ValueError:
                continue
            if isinstance(loaded, dict):
                entries[entry_key] = loaded
        return entries

    def _write_entries(self, entries: Entries) -> None:
        store = self.secret_store()
        existing_oauth = set(store.list_metadata(_OAUTH_PREFIX).keys())
        existing_bindings = set(store.list_metadata(_BINDING_PREFIX).keys())
        written_oauth: set[str] = set()
        written_bindings: set[str] = set()

        for entry_key, entry in entries.items():
            if not isinstance(entry, dict):
                continue
            if _is_account_entry(entry_key, entry):
                provider = str(entry.get("provider") or "unknown")
                scope_key = f"{_OAUTH_PREFIX}{provider}/{entry_key}"
                written_oauth.add(scope_key)
                payload = json.dumps(entry, separators=(",", ":"), sort_keys=True)
                scopes_raw = entry.get("declared_scopes") or entry.get("scopes") or []
                scopes = [str(s) for s in scopes_raw] if isinstance(scopes_raw, list) else []
                store.set_secret(
                    scope_key,
                    payload,
                    metadata={
                        "provider": provider,
                        "account_id": entry_key if entry_key.startswith("account_") else "",
                        "source_id": "" if entry_key.startswith("account_") else entry_key,
                        "export_class": "access_token_only",
                        "expires_at": _entry_expires_at(entry),
                        "scopes": scopes,
                        "label": f"{provider} ({entry_key})",
                        "extra": {
                            "principal": str(entry.get("principal") or ""),
                            "clio_id": str(entry.get("clio_id") or ""),
                            "host_id": str(entry.get("host_id") or ""),
                            "root": str(entry.get("root") or ""),
                            "mode": str(entry.get("mode") or ""),
                            "invalid": bool(entry.get("invalid", False)),
                        },
                    },
                )
            else:
                scope_key = f"{_BINDING_PREFIX}{entry_key}"
                written_bindings.add(scope_key)
                store.set_metadata(
                    scope_key,
                    {
                        "provider": str(entry.get("provider") or ""),
                        "source_id": entry_key,
                        "account_id": str(entry.get("account_id") or ""),
                        "extra": dict(entry),
                    },
                )

        for stale in existing_oauth - written_oauth:
            store.delete_secret(stale)
        for stale in existing_bindings - written_bindings:
            store.delete_metadata(stale)

    def _changed(self) -> None:
        callback = self.on_change
        if callback is not None:
            try:
                callback()
            except RuntimeError as exc:  # the listener's event loop has closed
                logging.getLogger(__name__).debug("storage auth listener closed: %s", exc)

    @staticmethod
    def _remote_session(provider: str) -> Any | None:
        from clio_agent.grants import get_active_remote_grant_session  # noqa: PLC0415

        session = get_active_remote_grant_session()
        if session is not None and session.covers_provider(provider):
            return session
        return None

    def connected(self, record: SourceRecord) -> bool:
        """Report usable account access and any source-specific consent still needed."""
        if record.source.provider in {"local", "obsidian"}:
            return record.connected
        if (remote := self._remote_session(record.source.provider)) is not None:
            return not remote.revoked
        if record.source.provider == "sftp":
            with self._lock:
                sftp_entry = self._sftp_credentials.get(record.source.id)
                if sftp_entry and self._matches(sftp_entry[0], record):
                    return True
                persisted = self._load_persisted_sftp(record.source.id)
                return bool(persisted and self._matches(persisted[0], record))
        if record.source.provider == "s3":
            from clio_agent.gact.storage import s3_keys  # noqa: PLC0415

            return s3_keys.connected(self, record)
        with self._lock:
            entries = self._entries()
            account = self._account(entries, record)
            binding = entries.get(record.source.id, {})
            return bool(
                account
                and not binding.get("consent_required")
                and not lacks_declared_scopes(account)
            )

    @staticmethod
    def account_login(principal: str, clio_id: str, provider: str) -> SourceRecord:
        """Bind provider-only OAuth to this user and host without creating a workspace source."""
        if provider not in {"google_drive", "globus", "github", "ndp"}:
            raise ValueError("This provider does not use browser sign-in")
        return SourceRecord(
            principal=principal,
            source=ConnectedSource(
                id="account-login-"
                + hashlib.sha256(f"{principal}\0{clio_id}\0{provider}".encode()).hexdigest(),
                provider=cast(Literal["google_drive", "globus", "github", "ndp"], provider),
                label=provider,
                root="account",
                owner=ResourceOwner(clio_id=clio_id, host_id="local"),
                capabilities=SourceCapabilities(),
            ),
        )

    def _entries(
        self,
        *,
        min_ttl_s: int = 0,
        resource_server: str | None = None,
    ) -> Entries:
        entries = self._read_entries_raw(min_ttl_s=min_ttl_s, resource_server=resource_server)
        if migrate_accounts(entries):
            self._write_entries(entries)
        return entries

    def _account(self, entries: Entries, record: SourceRecord) -> dict[str, object] | None:
        selected = account_for(entries, record)
        if selected is None:
            return None
        identifier, account = selected
        if not entries.get(record.source.id, {}).get("account_id"):
            entries[record.source.id] = {**source_binding(record), "account_id": identifier}
            self._write_entries(entries)
        return account

    def account_connected(
        self, principal: str, clio_id: str, provider: str, host_id: str = "local"
    ) -> bool:
        """Expose account status across workspaces without exposing account credentials."""
        if (remote := self._remote_session(provider)) is not None:
            return not remote.revoked
        with self._lock:
            return any(
                entry.get("kind") == "account"
                and owned_by(entry, principal, clio_id, host_id, provider)
                and usable(entry)
                and not lacks_declared_scopes(entry)
                for entry in self._entries().values()
            )

    def _revoke_entry(self, provider: str, tokens: dict[str, Any]) -> RevocationOutcome:
        if provider == "ndp":
            issuer = str(tokens.get("issuer") or "")
            client_id = str(tokens.get("client_id") or "")
            if (issuer, client_id) != ndp_oauth.configuration():
                return RevocationOutcome(
                    provider="ndp",
                    status="local_purged_public_client",
                    detail="NDP realm or client changed; local tokens purged",
                )
            revocation_endpoint = ""
            try:
                endpoints = ndp_oauth.discovery(issuer, int(time.time() // 300))
                revocation_endpoint = str(endpoints.get("revocation_endpoint") or "")
            except Exception:  # noqa: BLE001
                ndp_oauth.revoke(tokens)
                return RevocationOutcome(
                    provider="ndp",
                    status="network_failed_local_purged",
                    detail="NDP discovery failed; local tokens purged",
                )
            return revoke_provider_tokens(
                "ndp",
                tokens,
                client_id=client_id,
                revocation_endpoint=revocation_endpoint,
            )
        app: OAuthApplication | None = None
        try:
            app = application(provider)
        except Exception:  # noqa: BLE001
            app = None
        return revoke_provider_tokens(
            provider,
            tokens,
            client_id=app.client_id if app else "",
            client_secret=(app.client_secret or None) if app else None,
        )

    def sign_out(
        self, principal: str, clio_id: str, provider: str, host_id: str = "local"
    ) -> list[RevocationOutcome]:
        """Revoke upstream (when policy requires) and forget this user's provider logins."""
        from clio_agent.plugins import account_grants  # noqa: PLC0415
        from clio_agent.policy.loader import active_secret_storage_policy  # noqa: PLC0415
        from clio_agent.runtime import github_cli_account  # noqa: PLC0415

        outcomes: list[RevocationOutcome] = []
        try:
            policy, _ = active_secret_storage_policy()
            should_revoke = bool(policy.require_revoke_on_signout)
        except Exception:  # noqa: BLE001
            should_revoke = True

        with self._lock:
            entries = self._entries()
            if should_revoke:
                for entry in entries.values():
                    if owned_by(entry, principal, clio_id, host_id, provider):
                        tokens = entry.get("tokens")
                        if isinstance(tokens, dict):
                            outcomes.append(self._revoke_entry(provider, tokens))
            entries = {
                key: value
                for key, value in entries.items()
                if not owned_by(value, principal, clio_id, host_id, provider)
            }
            for key, flow in list(self._pending.items()):
                if (flow.principal, flow.clio_id, flow.host_id, flow.app.provider) == (
                    principal,
                    clio_id,
                    host_id,
                    provider,
                ):
                    self._remove_pending(key)
            pending_store.purge(
                self.secret_store(),
                owner=(principal, clio_id, host_id, provider),
            )
            self._exchanging = {
                key: flow
                for key, flow in self._exchanging.items()
                if (flow.principal, flow.clio_id, flow.host_id, flow.app.provider)
                != (principal, clio_id, host_id, provider)
            }
            self._write_entries(entries)

        if provider == "github":
            github_cli_account.remove_account()
        account_grants.remove_grants_for_provider(provider)
        try:
            from clio_agent.grants import get_local_issuer  # noqa: PLC0415

            get_local_issuer(self.secret_store()).revoke_all_for_provider(
                provider, reason="provider_sign_out"
            )
        except Exception:  # noqa: BLE001
            pass
        self._changed()
        return outcomes

    def seed_access_token(
        self,
        principal: str,
        clio_id: str,
        provider: str,
        access_token: str,
        *,
        username: str = "",
        refresh_token: str = "",
        expires_at: float | None = None,
        client_id: str | None = None,
    ) -> str:
        """Seed a provider account grant directly into ``SecretStore`` (for CI/test homes)."""
        if not access_token or not access_token.strip():
            raise ValueError("access_token must be non-empty")
        record = self.account_login(principal, clio_id, provider)
        resolved_client_id = client_id
        if resolved_client_id is None:
            try:
                resolved_client_id = application(provider).client_id
            except Exception:  # noqa: BLE001
                resolved_client_id = ""
        tokens: dict[str, object] = {
            "access_token": access_token.strip(),
            "refresh_token": refresh_token.strip(),
        }
        if expires_at is None:
            tokens["non_expiring"] = True
        else:
            tokens["expires_at"] = float(expires_at)
        if username:
            tokens["username"] = username
        if resolved_client_id:
            tokens["client_id"] = resolved_client_id

        with self._lock:
            entries = self._entries()
            account_id = "account_" + secrets.token_hex(16)
            entries[account_id] = {
                **source_binding(record),
                "kind": "account",
                "tokens": tokens,
                "saved_at": time.time(),
                "declared_scopes": list(declared_scopes(provider)),
            }
            entries[record.source.id] = {**source_binding(record), "account_id": account_id}
            self._write_entries(entries)
        self._changed()
        return account_id

    def credential_location(self, record: SourceRecord) -> CredentialLocationInfo | None:
        """Return non-secret provenance describing where ``record``'s credential lives."""
        provider = record.source.provider
        if provider == "sftp":
            with self._lock:
                if record.source.id in self._sftp_credentials:
                    return CredentialLocationInfo(
                        backend="memory",
                        store_label="Memory only (not persisted)",
                        scope=f"{_SFTP_PREFIX}{record.source.id}",
                    )
            return self.secret_store().location_for(f"{_SFTP_PREFIX}{record.source.id}")
        if provider == "s3":
            from clio_agent.gact.storage import s3_keys  # noqa: PLC0415

            return s3_keys.location(self, record.source.id)
        if provider == "obsidian":
            return None
        return self.account_location(provider)

    def _github_env_var(self) -> str:
        return next(
            (var for var in ("GH_TOKEN", "GITHUB_TOKEN") if os.environ.get(var, "").strip()),
            "",
        )

    def account_location(self, provider: str) -> CredentialLocationInfo:
        """Return non-secret provenance describing where ``provider``'s active credential lives."""
        if (remote := self._remote_session(provider)) is not None:
            return remote.location_for(provider)
        store = self.secret_store()
        posture = store.posture()
        store_usable = not posture.locked and posture.active_backend != "policy_blocked"
        prefix = f"{_OAUTH_PREFIX}{provider}/"
        metadata = store.list_metadata(prefix)
        keys = sorted(metadata.keys())
        active_keys = [k for k in keys if not metadata[k].extra.get("invalid")]
        if store_usable and active_keys:
            return store.location_for(active_keys[-1])
        scope_key = keys[-1] if keys else f"{prefix}default"
        if provider == "github":
            raw_env_var = self._github_env_var()
            if raw_env_var:
                return store.location_for_or_env(scope_key, env_var=raw_env_var)
        return store.location_for(scope_key)

    def account_credential_status(
        self, principal: str, clio_id: str, provider: str, host_id: str = "local"
    ) -> tuple[bool, CredentialLocationInfo]:
        """Return ``(authenticated, credential_location)`` from one unified resolution.

        True when CLIO's vault holds a usable grant or an allowed environment
        credential supplies the provider; False when policy blocks environment
        credentials or no usable credential exists.
        """
        if (remote := self._remote_session(provider)) is not None:
            return (not remote.revoked), remote.location_for(provider)
        store = self.secret_store()
        prefix = f"{_OAUTH_PREFIX}{provider}/"
        metadata = store.list_metadata(prefix)
        keys = sorted(metadata.keys())
        active_keys = [k for k in keys if not metadata[k].extra.get("invalid")]
        scope_key = keys[-1] if keys else f"{prefix}default"
        if self.account_connected(principal, clio_id, provider, host_id):
            return True, store.location_for(active_keys[-1] if active_keys else scope_key)
        if provider == "github":
            raw_env_var = self._github_env_var()
            if raw_env_var:
                loc = store.location_for_or_env(scope_key, env_var=raw_env_var)
                return loc.backend == "environment", loc
        return False, store.location_for(scope_key)

    def reset_source(self, source_id: str) -> None:
        """Clear only source consent and account selection when its setup changes."""
        with self._lock:
            self.disconnect(source_id)
            entries = self._entries()
            entries.pop(source_id, None)
            self._write_entries(entries)

    def reject_token(self, record: SourceRecord, token: str) -> None:
        """Invalidate a rejected grant only if it has not been replaced by a newer login."""
        with self._lock:
            entries = self._entries()
            account = self._account(entries, record)
            tokens = account.get("tokens") if account else None
            if account and isinstance(tokens, dict) and tokens.get("access_token") == token:
                account["invalid"] = True
                self._write_entries(entries)

    def reconnect(self, source_id: str) -> None:
        """Restore source access using its retained account, without another login."""
        with self._lock:
            entries = self._entries()
            if source_id in entries:
                entries[source_id].pop("disconnected", None)
                self._write_entries(entries)

    def _load_persisted_sftp(
        self, source_id: str
    ) -> tuple[dict[str, object], SftpCredentials] | None:
        from clio_agent.grants import get_local_issuer  # noqa: PLC0415

        store = self.secret_store()
        try:
            raw = get_local_issuer(store).acquire_local_secret(
                "sftp",
                secret_key=f"{_SFTP_PREFIX}{source_id}",
                resource=f"sftp:{source_id}",
            )
        except (SecretStoreBlockedError, SecretVaultLockedError):
            return None
        if not raw:
            return None
        try:
            loaded = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(loaded, dict):
            return None
        binding = loaded.get("binding")
        creds_raw = loaded.get("credentials")
        if not isinstance(binding, dict) or not isinstance(creds_raw, dict):
            return None
        try:
            creds = SftpCredentials.model_validate(creds_raw)
        except Exception:  # noqa: BLE001
            return None
        return dict(binding), creds

    def save_sftp_credentials(
        self,
        record: SourceRecord,
        credentials: SftpCredentials,
        *,
        remember: bool = False,
    ) -> None:
        """Store SFTP credentials in memory by default, or in ``SecretStore`` when ``remember=True``."""
        if record.source.provider != "sftp":
            raise ValueError("SFTP credentials require an SFTP source")
        if record.configuration.ssh_authentication == "password" and not credentials.password:
            raise ValueError("Enter the SFTP password")
        if record.configuration.ssh_authentication == "key" and not credentials.private_key:
            raise ValueError("Choose or paste an SSH private key")
        source = record.source
        binding: dict[str, object] = {
            "principal": record.principal,
            "clio_id": source.owner.clio_id,
            "host_id": source.owner.host_id,
            "provider": source.provider,
            "root": source.root,
            "mode": source.mode,
        }
        with self._lock:
            if remember:
                self._sftp_credentials.pop(source.id, None)
                creds_payload: dict[str, str] = {}
                if credentials.password is not None:
                    creds_payload["password"] = credentials.password.get_secret_value()
                if credentials.private_key is not None:
                    creds_payload["private_key"] = credentials.private_key.get_secret_value()
                if credentials.passphrase is not None:
                    creds_payload["passphrase"] = credentials.passphrase.get_secret_value()
                self.secret_store().set_secret(
                    f"{_SFTP_PREFIX}{source.id}",
                    json.dumps(
                        {"binding": binding, "credentials": creds_payload},
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                    metadata={
                        "provider": "sftp",
                        "source_id": source.id,
                        "export_class": "static_secret",
                        "label": f"SFTP credentials ({source.id})",
                        "extra": binding,
                    },
                )
            else:
                self._sftp_credentials[source.id] = (binding, credentials)
                self.secret_store().delete_secret(f"{_SFTP_PREFIX}{source.id}")

    def sftp_credentials(self, record: SourceRecord) -> SftpCredentials | None:
        """Resolve this source's live credentials; configured-key sources need none."""
        if record.configuration.ssh_authentication == "configured":
            return None
        with self._lock:
            entry = self._sftp_credentials.get(record.source.id)
            if entry and self._matches(entry[0], record):
                return entry[1]
            persisted = self._load_persisted_sftp(record.source.id)
            if persisted and self._matches(persisted[0], record):
                return persisted[1]
            raise PermissionError("Sign in to this SFTP source again on the connected CLIO")

    def require_globus_consent(self, record: SourceRecord, scopes: list[str]) -> None:
        """Retain credentials while requesting consent only for approved collections."""
        scopes = collection_scopes(record, scopes)
        if self._remote_session("globus") is not None:
            scope_list = ", ".join(scopes)
            raise PermissionError(
                f"Additional Globus collection consent is required on the issuing CLIO for "
                f"{record.configuration.collection_id}: {scope_list}"
            )
        with self._lock:
            entries = self._entries()
            account = self._account(entries, record)
            entry = entries.get(record.source.id)
            if not account or not entry or not self._matches(entry, record):
                raise PermissionError("Sign in to this source on the connected CLIO")
            previous = entry.get("consent_scopes", [])
            if not isinstance(previous, list) or any(
                not isinstance(scope, str) for scope in previous
            ):
                raise ValueError("Invalid saved Globus collection consent")
            scopes = collection_scopes(record, [*previous, *scopes])
            entry.update(consent_required=True, consent_scopes=scopes)
            self._write_entries(entries)

    def _globus_scopes(self, record: SourceRecord) -> str:
        with self._lock:
            entry = self._entries().get(record.source.id)
        if entry and self._matches(entry, record) and entry.get("consent_scopes"):
            scopes = entry["consent_scopes"]
            if not isinstance(scopes, list) or any(not isinstance(scope, str) for scope in scopes):
                raise ValueError("Invalid saved Globus collection consent")
            scopes = collection_scopes(record, scopes)
            if not any(scope.startswith(TRANSFER_SCOPE) for scope in scopes):
                scopes.insert(0, TRANSFER_SCOPE)
            return " ".join(scopes) + " offline_access"
        return TRANSFER_SCOPE + " offline_access"

    @staticmethod
    def _matches(entry: dict[str, object], record: SourceRecord) -> bool:
        source = record.source
        return (
            entry.get("principal") == record.principal
            and entry.get("clio_id") == source.owner.clio_id
            and entry.get("host_id") == source.owner.host_id
            and entry.get("provider") == source.provider
            and entry.get("root") == source.root
            and entry.get("mode") == source.mode
        )

    def start(
        self,
        record: SourceRecord,
        app: OAuthApplication | None = None,
        *,
        desktop_redirect: str | None = None,
        local_browser: bool = False,
    ) -> dict[str, Any]:
        """Create a bounded PKCE flow; return only the browser URL and opaque flow ID."""
        if self.secret_store().posture().locked:
            raise SecretVaultLockedError(
                "Encrypted secret vault is locked. Unlock it in Security settings to sign in."
            )
        app = app or application(record.source.provider)
        if desktop_redirect:
            callback = urlparse(desktop_redirect)
            valid_google = (
                record.source.provider == "google_drive"
                and callback.scheme == "http"
                and callback.hostname == "127.0.0.1"
                and callback.port is not None
                and callback.path == "/clio-storage-return"
                and not callback.username
                and not callback.password
                and not callback.query
                and not callback.fragment
            )
            valid_globus = (
                record.source.provider == "globus"
                and desktop_redirect == "http://localhost:48173/clio-storage-return"
            )
            if not valid_google and not valid_globus:
                raise ValueError("Invalid Desktop sign-in return address")
            app = replace(app, redirect_uri=desktop_redirect)
        if app.provider != record.source.provider:
            raise ValueError("The sign-in application does not match this source provider")
        if not app.client_id or not app.redirect_uri:
            raise ValueError(
                "CLIO's storage sign-in application has not been configured by the distributor"
            )
        redirect = urlparse(app.redirect_uri)
        if redirect.scheme != "https" and not (
            redirect.scheme == "http" and redirect.hostname in {"127.0.0.1", "localhost", "::1"}
        ):
            raise ValueError("Storage sign-in requires an approved HTTPS or loopback redirect")
        identifier, state, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        source = record.source
        pending = PendingSignIn(
            source.id,
            record.principal,
            source.owner.clio_id,
            source.owner.host_id,
            source.root,
            source.mode,
            app,
            state,
            verifier,
            time.time() + 600,
        )
        pending.write_access = record.linked_access != "read_only"
        pending.declared_scopes = tuple(declared_scopes(app.provider))
        with self._lock:
            now = time.time()
            for key, flow in list(self._pending.items()):
                if flow.expires_at <= now or flow.source_id == source.id:
                    self._remove_pending(key)
            persisted_live = pending_store.purge(
                self.secret_store(),
                now=now,
                source_id=source.id,
            )
            active_flows = set(self._pending.keys()) | set(persisted_live)
            if len(active_flows) >= 100:
                raise ValueError(
                    "Too many pending sign-in attempts; finish or cancel an existing attempt"
                )
            if local_browser and not desktop_redirect and app.provider == "google_drive":
                pending.receiver = StorageOAuthReturn(state, pending.expires_at)
                app = replace(app, redirect_uri=pending.receiver.redirect_uri)
                pending.app = app
            self._pending[identifier] = pending
            if app.provider not in {"github", "ndp"}:
                pending_store.save(self.secret_store(), identifier, pending)
        if app.provider in {"github", "ndp"}:
            try:
                device = (
                    ndp_oauth.begin(app, verifier, extra_scopes=pending.declared_scopes)
                    if app.provider == "ndp"
                    else github_oauth.begin(app.client_id)
                )
            except Exception:
                with self._lock:
                    self._remove_pending(identifier)
                raise
            with self._lock:
                if self._pending.get(identifier) is not pending:
                    raise PermissionError("Sign-in was cancelled; start again")
                pending.device = device
                pending.expires_at = device.expires_at
                pending_store.save(self.secret_store(), identifier, pending)
            return {
                "flow_id": identifier,
                "authorization_url": device.verification_uri,
                "user_code": device.user_code,
                "interval": device.interval,
            }
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        scope = with_scopes(
            (
                "https://www.googleapis.com/auth/drive.readonly"
                if record.linked_access == "read_only"
                else "https://www.googleapis.com/auth/drive"
            )
            if app.provider == "google_drive"
            else self._globus_scopes(record),
            list(pending.declared_scopes),
        )
        parameters = {
            "client_id": app.client_id,
            "redirect_uri": app.redirect_uri,
            "response_type": "code",
            "scope": scope,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if app.provider == "google_drive":
            parameters.update(access_type="offline", prompt="consent")
        return {
            "flow_id": identifier,
            "authorization_url": app.authorize_url + "?" + urlencode(parameters),
            "automatic_callback": pending.receiver is not None,
        }

    def _get_pending(self, identifier: str) -> PendingSignIn | None:
        pending = self._pending.get(identifier)
        if pending is not None:
            return pending
        restored = pending_store.load(self.secret_store(), identifier)
        if restored is not None:
            self._pending[identifier] = restored
        return restored

    def _remove_pending(self, identifier: str) -> PendingSignIn | None:
        pending = self._pending.pop(identifier, None)
        if pending is not None and pending.receiver is not None:
            pending.receiver.close()
        pending_store.delete(self.secret_store(), identifier)
        return pending

    def complete(
        self,
        record: SourceRecord,
        flow_id: str,
        callback_url: str,
        *,
        client: httpx.Client | None = None,
    ) -> bool:
        """Exchange a callback URL only for the source and user that initiated it."""
        if self.secret_store().posture().locked:
            raise SecretVaultLockedError(
                "Encrypted secret vault is locked. Unlock it in Security settings to sign in."
            )
        with self._lock:
            pending = self._get_pending(flow_id)
            if pending is None:  # never started here or already finished
                raise oauth_application.SignInUnknownError("Sign-in expired; start again")
            if pending.expires_at <= time.time():
                self._remove_pending(flow_id)
                raise ValueError("Sign-in expired; start again")
            source = record.source
            if pending.app.provider == "google_drive" and pending.write_access != (
                record.linked_access != "read_only"
            ):
                raise PermissionError("The requested folder access changed; start sign-in again")
            if (
                pending.source_id,
                pending.principal,
                pending.clio_id,
                pending.host_id,
                pending.root,
                pending.mode,
            ) != (
                source.id,
                record.principal,
                source.owner.clio_id,
                source.owner.host_id,
                source.root,
                source.mode,
            ):
                raise PermissionError(
                    "This sign-in belongs to another source, user or CLIO connection"
                )
            if pending.device is not None:
                return self._complete_device(record, flow_id, pending, client)
            if pending.receiver is not None and not callback_url.strip():
                callback_url = pending.receiver.result()
                if not callback_url:
                    return False
            callback = urlparse(callback_url.strip())
            expected = urlparse(pending.app.redirect_uri)
            native_code = (
                pending.app.provider == "globus"
                and pending.app.redirect_uri == "https://auth.globus.org/v2/web/auth-code"
                and not callback.scheme
                and not callback.query
                and bool(callback_url.strip())
                and len(callback_url.strip()) <= 4096
            )
            if not native_code and (callback.scheme, callback.netloc, callback.path) != (
                expected.scheme,
                expected.netloc,
                expected.path,
            ):
                raise ValueError("Paste the complete URL from CLIO's sign-in return page")
            query = parse_qs(callback.query)
            state = pending.state if native_code else query.get("state", [""])[0]
            code = callback_url.strip() if native_code else query.get("code", [""])[0]
            if hmac.compare_digest(state, pending.state) and query.get("error"):
                self._remove_pending(flow_id)
                raise ValueError("Sign-in was not approved. Try again when you are ready.")
            if not state or not hmac.compare_digest(state, pending.state) or not code:
                raise ValueError("The sign-in response is invalid or was not authorized")
            # Guard against concurrent exchanges of the same flow, but keep the pending
            # flow alive until the token exchange succeeds and grants are saved.
            if flow_id in self._exchanging:
                raise ValueError("Sign-in exchange is already in progress")
            self._exchanging[flow_id] = pending
        payload = {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": pending.app.client_id,
            "redirect_uri": pending.app.redirect_uri,
            "code_verifier": pending.verifier,
        }
        if pending.app.client_secret:
            payload["client_secret"] = pending.app.client_secret
        try:
            tokens = self._exchange(
                pending.app, payload, client, collection_id=record.configuration.collection_id
            )
        except Exception:
            with self._lock:
                self._exchanging.pop(flow_id, None)
            raise
        with self._lock:
            if (
                self._exchanging.pop(flow_id, None) is not pending
                or self._pending.get(flow_id) is not pending
            ):
                raise PermissionError("Sign-in was cancelled; start again")
            entries = self._entries()
            previous = entries.get(source.id)
            consent_scopes = (
                previous.get("consent_scopes", [])
                if previous and self._matches(previous, record)
                else []
            )
            account_id = "account_" + secrets.token_hex(16)
            entries[account_id] = {
                **source_binding(record),
                "kind": "account",
                "mode": "working_copy"
                if pending.write_access
                and (
                    "scope" not in tokens
                    or "https://www.googleapis.com/auth/drive" in str(tokens["scope"]).split()
                )
                else "read_only",
                "tokens": tokens,
                "saved_at": time.time(),
                "declared_scopes": list(pending.declared_scopes),
            }
            entries[source.id] = {
                **source_binding(record),
                "account_id": account_id,
                "consent_scopes": consent_scopes,
            }
            self._write_entries(entries)
            self._remove_pending(flow_id)
        self._changed()
        return True

    def _complete_device(
        self,
        record: SourceRecord,
        flow_id: str,
        pending: PendingSignIn,
        client: httpx.Client | None,
    ) -> bool:
        """Poll under the auth lock so disconnect/sign-out cannot race a saved grant."""
        assert pending.device is not None
        prior_interval = pending.device.interval
        try:
            tokens = (
                ndp_oauth.poll(pending.device, pending.app, pending.verifier, client)
                if pending.app.provider == "ndp"
                else github_oauth.poll(pending.device, pending.app.client_id, client)
            )
        except Exception as exc:
            if "could not be reached" not in str(exc):
                self._remove_pending(flow_id)
            raise
        if tokens is None:
            if pending.device.interval != prior_interval:
                pending_store.save(self.secret_store(), flow_id, pending)
            return False
        if self._pending.get(flow_id) is not pending:
            raise PermissionError("This sign-in was cancelled")
        entries = self._entries()
        account_id = "account_" + secrets.token_hex(16)
        entries[account_id] = {
            **source_binding(record),
            "kind": "account",
            "tokens": tokens,
            "saved_at": time.time(),
            "declared_scopes": list(pending.declared_scopes),
        }
        entries[record.source.id] = {**source_binding(record), "account_id": account_id}
        self._write_entries(entries)
        self._remove_pending(flow_id)
        self._changed()
        return True

    @staticmethod
    def _exchange(
        app: OAuthApplication,
        payload: dict[str, str],
        client: httpx.Client | None = None,
        *,
        collection_id: str = "",
        resource_server: str = "transfer.api.globus.org",
    ) -> dict[str, object]:
        owned = client is None
        client = client or httpx.Client(timeout=30, follow_redirects=False)
        try:
            response = client.post(
                app.token_url, data=payload, headers={"Accept": "application/json"}
            )
            if not response.is_success:
                provider_error = ""
                try:
                    err_body = response.json()
                    if isinstance(err_body, dict):
                        provider_error = str(
                            err_body.get("error_description")
                            or err_body.get("message")
                            or err_body.get("detail")
                            or err_body.get("error")
                            or ""
                        ).strip()
                except Exception:  # noqa: BLE001
                    provider_error = response.text.strip()[:300]
                raise ValueError(
                    provider_error or "Storage authorization was rejected; start sign-in again"
                )
            tokens = response.json()
            if app.provider == "github":
                return github_oauth.token_bundle(tokens)
            candidates: list[dict[str, Any]] = []
            if app.provider == "globus":
                candidates = [tokens, *tokens.get("other_tokens", [])]
                tokens = next(
                    (row for row in candidates if row.get("resource_server") == resource_server),
                    {},
                )
            if not isinstance(tokens, dict) or not isinstance(tokens.get("access_token"), str):
                raise ValueError("Storage authorization returned no usable access token")
            result: dict[str, object] = {
                "access_token": tokens["access_token"],
                "refresh_token": tokens.get("refresh_token", ""),
                "expires_at": time.time() + float(tokens.get("expires_in", 3600)),
            }
            if "scope" in tokens:
                result["scope"] = str(tokens["scope"])
            if app.provider == "globus":
                collection_tokens = {
                    row["resource_server"]: {
                        "access_token": row["access_token"],
                        "refresh_token": row.get("refresh_token", ""),
                        "expires_at": time.time() + float(row.get("expires_in", 3600)),
                    }
                    for row in candidates
                    if isinstance(row.get("resource_server"), str)
                    and row["resource_server"]
                    and (not collection_id or row["resource_server"] == collection_id)
                    and isinstance(row.get("access_token"), str)
                    and f"https://auth.globus.org/scopes/{row['resource_server']}/https"
                    in str(row.get("scope", "")).split()
                }
                if collection_tokens or collection_id:
                    result["collection_tokens"] = collection_tokens
            if app.provider == "globus":
                # HS4: tokens for other resource servers whose scopes a plugin declared.
                if scope_tokens := globus_scope_tokens(candidates, resource_server):
                    result["scope_tokens"] = scope_tokens
            return result
        except httpx.HTTPError as exc:
            raise ValueError("The storage sign-in service could not be reached") from exc
        finally:
            if owned:
                client.close()

    def token(
        self,
        record: SourceRecord,
        *,
        resource_server: str | None = None,
        refresh_within: float = 60.0,
    ) -> str:
        """Resolve/refresh a credential privately for an approved provider adapter.

        The credential is refreshed when it expires within ``refresh_within`` seconds.
        """
        if (remote := self._remote_session(record.source.provider)) is not None:
            resp = remote.acquire_provider_credential(
                record.source.provider,
                resource=f"{record.source.provider}:*",
                resource_server=resource_server,
                min_ttl_s=max(0, int(refresh_within)),
            )
            if not resp.credential:
                raise PermissionError("Remote grant issuer returned empty credential material")
            return resp.credential
        with self._lock:
            entries = self._entries(
                min_ttl_s=max(0, int(refresh_within)),
                resource_server=resource_server,
            )
            entry = self._account(entries, record)
            if not entry:
                raise PermissionError("Sign in to this source on the connected CLIO")
            tokens = entry.get("tokens")
            if not isinstance(tokens, dict):
                raise PermissionError("Sign in to this source again")
            bundle = tokens
            scope_tokens = bundle.get("scope_tokens")
            if (
                resource_server is not None
                and isinstance(scope_tokens, dict)
                and isinstance(scope_tokens.get(resource_server), dict)
            ):
                tokens = scope_tokens[resource_server]
            elif resource_server is not None:
                expected_collection = record.configuration.collection_id or (
                    record.source.root.split(":", 1)[0]
                    if record.source.provider == "globus" and ":" in record.source.root
                    else ""
                )
                if record.source.provider != "globus" or resource_server != expected_collection:
                    raise PermissionError("The credential belongs to another collection")
                collections = bundle.get("collection_tokens", {})
                tokens = collections.get(resource_server) if isinstance(collections, dict) else None
                if not isinstance(tokens, dict):
                    raise PermissionError("Authorize downloads from this collection")
            if (
                not tokens.get("non_expiring")
                and float(tokens.get("expires_at", 0)) < time.time() + refresh_within
            ):
                refresh = tokens.get("refresh_token")
                if not refresh:
                    raise PermissionError("Storage sign-in expired; sign in again")
                app = application(record.source.provider)
                if record.source.provider == "github" and tokens.get("client_id") != app.client_id:
                    raise PermissionError("The GitHub application changed; sign in again")
                if (
                    record.source.provider == "ndp"
                    and (tokens.get("issuer"), tokens.get("client_id")) != ndp_oauth.configuration()
                ):
                    raise PermissionError("The NDP realm or client changed; sign in again")
                payload = {
                    "grant_type": "refresh_token",
                    "refresh_token": str(refresh),
                    "client_id": app.client_id,
                }
                if app.client_secret:
                    payload["client_secret"] = app.client_secret
                try:
                    refreshed = self._exchange(
                        app, payload, resource_server=resource_server or "transfer.api.globus.org"
                    )
                except ValueError as exc:
                    if "authorization was rejected" in str(exc):
                        entry["invalid"] = True
                        self._write_entries(entries)
                    raise
                # A resource-server refresh must not discard the other server's tokens.
                tokens.update(refreshed)
                if not tokens.get("refresh_token"):
                    tokens["refresh_token"] = refresh
                self._write_entries(entries)
            return str(tokens["access_token"])

    def account_token(
        self, principal: str, clio_id: str, provider: str, *, refresh_within: float = 60.0
    ) -> tuple[str, int]:
        """The account's own credential and its remaining seconds, for a model provider.

        The same :meth:`token` path sources use (refresh included); there is no
        source record, so the account itself is the lookup key. A refreshable grant
        is refreshed once it expires within ``refresh_within`` seconds, so a
        consumer with a minimum lifetime passes that minimum plus a margin. A grant
        that cannot be refreshed is returned as-is until it expires, with its real
        remaining life, so the consumer's own rejection is what the caller sees. A
        non-expiring grant reports :data:`NON_EXPIRING_TOKEN_LIFETIME_S`.
        """
        if (remote := self._remote_session(provider)) is not None:
            from clio_agent.grants import parse_utc_iso  # noqa: PLC0415

            resp = remote.acquire_provider_credential(
                provider,
                resource=f"{provider}:*",
                min_ttl_s=max(0, int(refresh_within)),
            )
            if resp.expires_at:
                ttl = max(1, int(parse_utc_iso(resp.expires_at) - time.time()))
            else:
                ttl = NON_EXPIRING_TOKEN_LIFETIME_S
            if not resp.credential:
                raise PermissionError("Remote grant issuer returned empty credential material")
            return resp.credential, ttl
        record = self.account_login(principal, clio_id, provider)
        with self._lock:
            if not self.connected(record):
                raise PermissionError(f"Sign in to {provider} on this CLIO")
            current = (self._account(self._entries(), record) or {}).get("tokens")
            refreshable = isinstance(current, dict) and bool(current.get("refresh_token"))
            token = self.token(record, refresh_within=refresh_within if refreshable else 60.0)
            entry = self._account(self._entries(), record) or {}
            tokens = entry.get("tokens")
            if not isinstance(tokens, dict) or tokens.get("non_expiring"):
                return token, NON_EXPIRING_TOKEN_LIFETIME_S
            return token, max(1, int(float(tokens.get("expires_at", 0)) - time.time()))

    def grant_tokens(
        self, principal: str, clio_id: str, provider: str, *, refresh_within: float
    ) -> list[dict[str, object]]:
        """The account's current tokens as grant-file rows (HS4), refreshed when near expiry.

        One row per resource server the grant covers; refresh tokens are never included.
        Empty when the account is not connected or lacks a declared scope.
        """
        if (remote := self._remote_session(provider)) is not None:
            from clio_agent.grants import parse_utc_iso  # noqa: PLC0415

            if remote.revoked:
                return []
            main_server = "transfer.api.globus.org" if provider == "globus" else ""
            resp = remote.acquire_provider_credential(
                provider,
                resource=f"{provider}:*",
                resource_server=main_server or None,
                min_ttl_s=max(0, int(refresh_within)),
            )
            if not resp.credential:
                return []
            expires_at = parse_utc_iso(resp.expires_at) if resp.expires_at else 0.0
            return [
                {
                    "provider": provider,
                    "access_token": resp.credential,
                    "resource_server": main_server,
                    "expires_at": expires_at,
                    "non_expiring": not bool(resp.expires_at),
                }
            ]
        record = self.account_login(principal, clio_id, provider)
        with self._lock:
            if not self.connected(record):
                return []
            main_server = "transfer.api.globus.org" if provider == "globus" else ""
            self.token(record, refresh_within=refresh_within)
            entry = self._account(self._entries(), record) or {}
            tokens = entry.get("tokens")
            if not isinstance(tokens, dict):
                return []
            extra = tokens.get("scope_tokens")
            for server in list(extra) if isinstance(extra, dict) else []:
                try:
                    self.token(record, resource_server=server, refresh_within=refresh_within)
                except (PermissionError, ValueError):
                    continue
            entry = self._account(self._entries(), record) or {}
            tokens = entry.get("tokens")
            if not isinstance(tokens, dict):
                return []
            return grant_rows(entry, tokens, main_server)

    def cancel(self, record: SourceRecord, flow_id: str) -> None:
        """Cancel only this owner's pending sign-in flow without signing out other sources."""
        with self._lock:
            flow = self._get_pending(flow_id)
            if flow and (flow.source_id, flow.principal, flow.clio_id) == (
                record.source.id,
                record.principal,
                record.source.owner.clio_id,
            ):
                self._remove_pending(flow_id)
                self._exchanging.pop(flow_id, None)

    def account_name(self, principal: str, clio_id: str, provider: str) -> str:
        """Return a profile label only, never credential material or token role claims."""
        with self._lock:
            for entry in self._entries().values():
                if owned_by(entry, principal, clio_id, "local", provider) and usable(entry):
                    tokens = entry.get("tokens")
                    if isinstance(tokens, dict):
                        return str(tokens.get("username", ""))
        return ""

    def disconnect(self, source_id: str) -> None:
        """Stop this source and its pending flows, retaining reusable browser accounts."""
        with self._lock:
            self._sftp_credentials.pop(source_id, None)
            self.secret_store().delete_secret(f"{_SFTP_PREFIX}{source_id}")
            from clio_agent.gact.storage import s3_keys  # noqa: PLC0415

            s3_keys.forget(self, source_id)
            for key, value in list(self._pending.items()):
                if value.source_id == source_id:
                    self._remove_pending(key)
            pending_store.purge(self.secret_store(), source_id=source_id)
            self._exchanging = {
                key: value
                for key, value in self._exchanging.items()
                if value.source_id != source_id
            }
            entries = self._entries()
            if source_id in entries:
                entries[source_id]["disconnected"] = True
                self._write_entries(entries)
        self._changed()
