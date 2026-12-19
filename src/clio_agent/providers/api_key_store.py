"""Durable per-provider API key store (the picker's "Save key").

A key saved from a client lives here, in one 0600 JSON file under the user's
secret store (``storage-auth``), persisted through
:class:`clio_agent.tools.atomic_json_store.AtomicJsonFileStore` (atomic,
created at 0600) -- the same durable credential store the Codex subscription
credential and MCP OAuth tokens use. Every read goes to the file, so a
restarted service sees exactly what was saved before it stopped; there is no
in-memory copy that could outlive or diverge from it.

Resolution order for a provider's default key (see
:func:`clio_agent.providers.model_discovery.resolve_cloud_api_key` and
:func:`clio_agent.providers.credentials.resolve`): a key saved here wins, then
the provider's own environment variable, then ``CLIO_LM_API_KEY``. Never log a
key: only provider ids and typed reasons reach the trace.
"""

from __future__ import annotations

import os
from pathlib import Path

from clio_schemas.secret_storage import CredentialLocationInfo

from clio_agent import paths
from clio_agent.secrets import (
    SecretStore,
    SecretStoreBlockedError,
    SecretVaultLockedError,
    get_secret_store,
    migrate_legacy_secrets,
)

__all__ = ["ProviderApiKeyStore", "stored_api_key"]

_FILE_BASENAME = "provider_api_keys.json"
_KEY_PREFIX = "provider-key/"


def _raw_api_key_env_var(provider_id: str) -> str:
    """Return the non-empty environment variable name matching ``provider_id``, or ``""``."""
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415

    provider = get_provider(provider_id)
    env_name = (provider.api_key_env or "") if provider is not None else ""
    if env_name and os.environ.get(env_name, "").strip():
        return env_name
    if (provider is None or provider.requires_api_key) and os.environ.get(
        "CLIO_LM_API_KEY", ""
    ).strip():
        return "CLIO_LM_API_KEY"
    return ""


def _default_path() -> Path:
    # Resolved per call, never baked in: ``user_config_dir`` follows
    # ``CLIO_USER_DIR`` (per-test / per-stack isolation).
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


class ProviderApiKeyStore:
    """Save, load and clear the API key a client saved for one provider."""

    def __init__(self, *, path: Path | None = None) -> None:
        self._explicit_path = path

    def _store(self) -> tuple[SecretStore, Path]:
        store, legacy_path = _resolve_store(self._explicit_path)
        if legacy_path.is_file():
            migrate_legacy_secrets(store, config_dir=legacy_path.parent.parent)
        return store, legacy_path

    @staticmethod
    def _scope_key(provider_id: str) -> str:
        return f"{_KEY_PREFIX}{provider_id}"

    def load(self, provider_id: str) -> str:
        """The saved key for ``provider_id``, or ``""`` when none was saved."""
        from clio_agent.grants import get_local_issuer  # noqa: PLC0415

        store, _ = self._store()
        issuer = get_local_issuer(store)
        catalog_id = provider_id if issuer.catalog.has(provider_id) else "llm_api"
        try:
            key = issuer.acquire_local_secret(
                catalog_id,
                secret_key=self._scope_key(provider_id),
                resource=f"model:{provider_id}",
            )
        except (SecretStoreBlockedError, SecretVaultLockedError):
            return ""
        return key if isinstance(key, str) else ""

    def save(self, provider_id: str, api_key: str) -> None:
        """Persist ``api_key`` for ``provider_id``, replacing any previous one."""
        if not api_key:
            raise ValueError("api_key must be non-empty")
        store, _ = self._store()
        store.set_secret(
            self._scope_key(provider_id),
            api_key,
            metadata={
                "provider": provider_id,
                "export_class": "static_secret",
                "label": f"Provider API key ({provider_id})",
            },
        )

    def clear(self, provider_id: str) -> bool:
        """Delete the saved key for ``provider_id``; ``True`` when one existed."""
        store, _ = self._store()
        deleted = store.delete_secret(self._scope_key(provider_id))
        try:
            from clio_agent.grants import get_local_issuer  # noqa: PLC0415

            get_local_issuer(store).revoke_all_for_provider(provider_id, reason="provider_sign_out")
        except Exception:  # noqa: BLE001
            pass
        return deleted

    def location(self, provider_id: str) -> CredentialLocationInfo:
        """Return non-secret provenance describing where ``provider_id``'s active key comes from."""
        store, _ = self._store()
        from clio_agent.grants.remote_broker import (  # noqa: PLC0415
            get_active_remote_grant_session,
        )

        remote = get_active_remote_grant_session()
        if remote is not None and remote.covers_provider(provider_id):
            return remote.location_for(provider_id)
        scope_key = self._scope_key(provider_id)
        if self.load(provider_id):
            return store.location_for(scope_key)
        if self._explicit_path is None:
            from clio_agent.gact.local_server_store import (  # noqa: PLC0415
                LocalServerStoreError,
                get_server,
            )

            try:
                entry = get_server(provider_id)
            except LocalServerStoreError:
                entry = None
            if entry is not None and entry.credential_ref and self.load(entry.credential_ref):
                return store.location_for(self._scope_key(entry.credential_ref))
        return store.location_for_or_env(scope_key, env_var=_raw_api_key_env_var(provider_id))


def stored_api_key(provider_id: str) -> str:
    """The key for ``provider_id``: one a client saved, else its managed deployment's.

    A CLIO-managed model server saved as this provider's server ("Use in
    Models") carries the secret-store id of its deployment key
    (``credential_ref``); that key is resolved here, so discovery, probes and
    chat all send it without anyone copying it. ``""`` when there is none.
    """
    try:
        store = ProviderApiKeyStore()
    except paths.HomeDirectoryUnavailable:
        # An environment-only service user has no saved key store to consult.
        # Saving still fails explicitly; never invent a cwd-relative credential file.
        return ""
    own = store.load(provider_id)
    if own:
        return own
    from clio_agent.gact.local_server_store import (  # noqa: PLC0415
        LocalServerStoreError,
        get_server,
    )

    try:
        entry = get_server(provider_id)
    except LocalServerStoreError:
        # The config file is reported by the routes that edit it; with no
        # readable entry there is no linked deployment key to send.
        return ""
    return store.load(entry.credential_ref) if entry is not None and entry.credential_ref else ""
