"""Durable OAuth token & static secret storage for MCP servers, backed by ``SecretStore``."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_schemas.secret_storage import CredentialLocationInfo

from clio_agent import paths
from clio_agent.runtime import trace
from clio_agent.secrets import (
    SecretStore,
    SecretStoreBlockedError,
    SecretVaultLockedError,
    get_secret_store,
    migrate_legacy_secrets,
)

if TYPE_CHECKING:
    from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

__all__ = ["DurableFileTokenStorage"]

_FILE_BASENAME = "mcp_oauth_tokens.json"
_SERVER_SECRETS_KEY = "clio-server-secrets"
_lock = threading.Lock()


def _default_path() -> Path:
    return paths.secret_file(_FILE_BASENAME)


def _resolve_store(path: Path | None) -> tuple[SecretStore, Path]:
    target_path = path or _default_path()
    try:
        default_dir = paths.secret_store_dir().resolve()
    except paths.HomeDirectoryUnavailable:
        default_dir = None
    if path is not None and (default_dir is None or path.parent.resolve() != default_dir):
        return SecretStore(secret_dir=path.parent, override="file"), target_path
    return get_secret_store(), target_path


class DurableFileTokenStorage:
    """``SecretStore``-backed SDK token storage for one server and optional saved connection.

    Args:
        server_url: The MCP server URL this instance's tokens/client-info are
            scoped to -- never shared across a different ``server_url`` (H8:
            credentials never reused across authorization servers).
        path: Override for the backing directory (tests only; defaults to
            ``paths.secret_store_dir() / "mcp_oauth_tokens.json"``).
        connection_id: Saved connection name; isolates separate accounts at the same URL.
    """

    def __init__(
        self, server_url: str, *, path: Path | None = None, connection_id: str | None = None
    ) -> None:
        self._server_url = server_url
        self.connection_id = connection_id or ""
        self._entry_key = (
            json.dumps([server_url, connection_id], separators=(",", ":"))
            if connection_id
            else server_url
        )
        self._explicit_path = path
        self._isolated_store: SecretStore | None = None
        with _lock:
            self._generation = self._current_generation()

    @property
    def server_url(self) -> str:
        return self._server_url

    def _store(self) -> SecretStore:
        if self._isolated_store is not None:
            return self._isolated_store
        store, legacy_path = _resolve_store(self._explicit_path)
        if self._explicit_path is not None and store is not get_secret_store():
            self._isolated_store = store
        if legacy_path.is_file():
            migrate_legacy_secrets(store, config_dir=legacy_path.parent.parent)
        return store

    @property
    def _tokens_key(self) -> str:
        return f"mcp-oauth/{self._entry_key}/tokens"

    @property
    def _client_key(self) -> str:
        return f"mcp-oauth/{self._entry_key}/client"

    @property
    def _meta_key(self) -> str:
        return f"mcp-oauth/{self._entry_key}/meta"

    def _secret_prefix(self) -> str:
        if self._server_url == _SERVER_SECRETS_KEY and self.connection_id:
            return f"mcp-secret/{self.connection_id}/"
        if self.connection_id:
            return f"mcp-secret/{self._entry_key}/"
        return f"mcp-secret/{self._entry_key}/"

    def _meta_extra(self) -> dict[str, Any]:
        meta = self._store().get_metadata(self._meta_key)
        if meta is not None and isinstance(meta.extra, dict):
            return dict(meta.extra)
        return {}

    def _save_meta_extra(self, extra: dict[str, Any]) -> None:
        self._store().set_metadata(
            self._meta_key,
            {
                "provider": "mcp",
                "source_id": self.connection_id or self._server_url,
                "extra": extra,
            },
        )

    def _current_generation(self) -> int:
        gen = self._meta_extra().get("generation", 0)
        return int(gen) if isinstance(gen, int) else 0

    def _load_token_blob(self) -> dict[str, Any] | None:
        from clio_agent.grants import get_local_issuer  # noqa: PLC0415

        store = self._store()
        try:
            raw = get_local_issuer(store).acquire_local_secret(
                "mcp",
                secret_key=self._tokens_key,
                resource=f"mcp:{self._server_url}",
            )
        except (SecretStoreBlockedError, SecretVaultLockedError):
            return None
        if not raw:
            return None
        try:
            loaded = json.loads(raw)
        except ValueError:
            return None
        return loaded if isinstance(loaded, dict) else None

    async def get_tokens(self) -> "OAuthToken | None":
        """Return the persisted token bundle, or ``None`` on a miss/unreadable entry."""
        from mcp.shared.auth import OAuthToken

        with _lock:
            blob = self._load_token_blob()
        raw = blob.get("tokens") if blob else None
        if raw is None:
            return None
        try:
            return OAuthToken.model_validate(raw)
        except Exception as exc:  # noqa: BLE001 - malformed entry degrades to a fresh OAuth flow
            trace.event(
                "TOOLS",
                "mcp_oauth_storage_tokens_undecodable server=%s reason=%s",
                self._server_url,
                exc,
            )
            return None

    def has_tokens(self) -> bool:
        """Check durable authorization without starting discovery or browser interaction."""
        from mcp.shared.auth import OAuthToken

        with _lock:
            if self._current_generation() != self._generation:
                return False
            blob = self._load_token_blob()
        if not blob:
            return False
        try:
            return bool(OAuthToken.model_validate(blob.get("tokens")).access_token)
        except (ValueError, TypeError):
            return False

    def clear(self, *, client_only: bool = False) -> None:
        """Forget this connection's credentials, preserving other server entries."""
        with _lock:
            store = self._store()
            if client_only:
                store.delete_secret(self._client_key)
                return
            next_gen = self._current_generation() + 1
            store.delete_secret(self._tokens_key)
            store.delete_secret(self._client_key)
            self._save_meta_extra({"generation": next_gen})

    def authorization_context(self) -> dict[str, object]:
        """Read the validated SDK metadata and absolute expiry needed after restart."""
        with _lock:
            if self._current_generation() != self._generation:
                return {}
            extra = self._meta_extra()
            context = extra.get("authorization_context")
            if isinstance(context, dict):
                return dict(context)
            blob = self._load_token_blob() or {}
            fallback = blob.get("authorization_context")
            return dict(fallback) if isinstance(fallback, dict) else {}

    def save_authorization_context(self, metadata: dict[str, object], issuer: str | None) -> None:
        """Persist SDK-validated discovery metadata without changing credential ownership."""
        with _lock:
            if self._current_generation() != self._generation:
                return
            extra = self._meta_extra()
            extra["authorization_context"] = {"metadata": metadata, "issuer": issuer}
            self._save_meta_extra(extra)

    def token_expiry(self) -> float | None:
        """Return the original expiry, never a new lifetime measured from process start."""
        with _lock:
            tok_meta = self._store().get_metadata(self._tokens_key)
            if tok_meta is not None and tok_meta.expires_at is not None:
                return float(tok_meta.expires_at)
            extra = self._meta_extra()
            expiry = extra.get("token_expires_at")
            if isinstance(expiry, (int, float)):
                return float(expiry)
            blob = self._load_token_blob() or {}
            blob_exp = blob.get("token_expires_at")
            return float(blob_exp) if isinstance(blob_exp, (int, float)) else None

    async def set_tokens(self, tokens: "OAuthToken") -> None:
        """Persist the token bundle for this instance's server URL."""
        try:
            with _lock:
                if self._current_generation() != self._generation:
                    return  # An in-flight refresh cannot restore credentials after sign-out.
                expires_at = (
                    time.time() + tokens.expires_in if tokens.expires_in is not None else None
                )
                extra = self._meta_extra()
                blob: dict[str, Any] = {
                    "tokens": tokens.model_dump(mode="json", exclude_none=True),
                    "token_expires_at": expires_at,
                    "generation": self._generation,
                }
                if "authorization_context" in extra:
                    blob["authorization_context"] = extra["authorization_context"]
                self._store().set_secret(
                    self._tokens_key,
                    json.dumps(blob, separators=(",", ":"), sort_keys=True),
                    metadata={
                        "provider": "mcp",
                        "source_id": self.connection_id or self._server_url,
                        "export_class": "access_token_only",
                        "expires_at": expires_at,
                        "label": f"MCP OAuth tokens ({self.connection_id or self._server_url})",
                    },
                )
                extra["generation"] = self._generation
                if expires_at is not None:
                    extra["token_expires_at"] = expires_at
                self._save_meta_extra(extra)
        except Exception as exc:  # noqa: BLE001 - durability-only failure
            trace.event(
                "TOOLS",
                "mcp_oauth_storage_tokens_store_failed server=%s reason=%s",
                self._server_url,
                exc,
            )

    def secret_values(self) -> dict[str, str]:
        """A connection's secrets the person typed (CN8); never returned to a client."""
        from clio_agent.grants import get_local_issuer  # noqa: PLC0415

        with _lock:
            store = self._store()
            issuer = get_local_issuer(store)
            prefix = self._secret_prefix()
            found: dict[str, str] = {}
            for scope_key in store.list_metadata(prefix):
                name = scope_key[len(prefix) :]
                try:
                    val = issuer.acquire_local_secret(
                        "mcp",
                        secret_key=scope_key,
                        resource=f"mcp:{self._server_url}",
                    )
                except (SecretStoreBlockedError, SecretVaultLockedError):
                    continue
                if val is not None:
                    found[name] = val
            return found

    def set_secret_values(self, values: dict[str, str | None]) -> None:
        """Store (or, with ``None``, forget) secrets beside this connection's credentials."""
        with _lock:
            store = self._store()
            prefix = self._secret_prefix()
            for key, value in values.items():
                scope_key = f"{prefix}{key}"
                if value:
                    store.set_secret(
                        scope_key,
                        value,
                        metadata={
                            "provider": "mcp",
                            "source_id": self.connection_id or self._server_url,
                            "export_class": "static_secret",
                            "label": f"MCP secret ({self.connection_id or self._server_url}/{key})",
                        },
                    )
                else:
                    store.delete_secret(scope_key)

    async def get_client_info(self) -> "OAuthClientInformationFull | None":
        """Return the persisted dynamically-registered client info, or ``None``."""
        from mcp.shared.auth import OAuthClientInformationFull

        from clio_agent.grants import get_local_issuer  # noqa: PLC0415

        with _lock:
            store = self._store()
            try:
                raw_text = get_local_issuer(store).acquire_local_secret(
                    "mcp",
                    secret_key=self._client_key,
                    resource=f"mcp:{self._server_url}",
                )
            except (SecretStoreBlockedError, SecretVaultLockedError):
                return None
        if not raw_text:
            return None
        try:
            raw = json.loads(raw_text)
            return OAuthClientInformationFull.model_validate(raw)
        except Exception as exc:  # noqa: BLE001 - malformed entry degrades to re-registration
            trace.event(
                "TOOLS",
                "mcp_oauth_storage_client_info_undecodable server=%s reason=%s",
                self._server_url,
                exc,
            )
            return None

    async def set_client_info(self, client_info: "OAuthClientInformationFull") -> None:
        """Persist dynamically-registered client info for this instance's server URL."""
        try:
            with _lock:
                if self._current_generation() != self._generation:
                    return
                payload = json.dumps(
                    client_info.model_dump(mode="json", exclude_none=True),
                    separators=(",", ":"),
                    sort_keys=True,
                )
                self._store().set_secret(
                    self._client_key,
                    payload,
                    metadata={
                        "provider": "mcp",
                        "source_id": self.connection_id or self._server_url,
                        "export_class": "static_secret",
                        "label": f"MCP OAuth client ({self.connection_id or self._server_url})",
                    },
                )
        except Exception as exc:  # noqa: BLE001 - see set_tokens: durability-only failure
            trace.event(
                "TOOLS",
                "mcp_oauth_storage_client_info_store_failed server=%s reason=%s",
                self._server_url,
                exc,
            )

    def credential_location(self) -> CredentialLocationInfo:
        """Return non-secret provenance describing where this MCP connection's credentials live."""
        return self._store().location_for(self._tokens_key)
