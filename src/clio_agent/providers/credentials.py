"""Keyed, read-only credential resolution for LM providers.

This is the owner module for turning a *credential reference* (a key, never
an inline secret) into an actual ``api_key``. It is deliberately read-only:
``resolve`` computes a value **fresh per call and returns it** — it NEVER
writes ``os.environ`` or any process-global state. That property is what makes
per-expert / per-node credential resolution safe under concurrency (design:
``docs/archive/per-expert-provider-lm.md`` §3.2): N experts on N providers can
resolve independently with zero contention and no shared mutable global.

All stored credentials and external env fallbacks are resolved through CLIO's
:class:`~clio_agent.vault.Vault`.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import timedelta
from typing import TYPE_CHECKING

from clio_schemas.vault import (
    ApiKey,
    Bearer,
    Credential,
    CredentialExpired,
    CredentialMissing,
    VaultError,
)

from clio_agent.providers.catalog import as_cloud_api_key_env
from clio_agent.vault import get_vault

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from clio_agent.providers.lm_spec import LMSpec

# Environment variable names for the well-known per-provider cloud API keys.
_CLOUD_API_KEY_ENV: dict[str, str] = as_cloud_api_key_env()

# Prefix for the per-account named-credential env vars. A ref
# ``"openai:acctB"`` reads ``CLIO_CRED_OPENAI_ACCTB``.
_NAMED_CRED_ENV_PREFIX = "CLIO_CRED_"

_DEFAULT_MIN_LIFE = timedelta(minutes=5)
_ROTATING_PROVIDERS = frozenset({"argonne", "codex", "copilot", "github"})


def _is_site_vault() -> bool:
    return bool(os.environ.get("CLIO_VAULT_DIR", "").strip())


def _secret_text(cred: Credential) -> str:
    if isinstance(cred.secret, ApiKey):
        return cred.secret.key.strip()
    if isinstance(cred.secret, Bearer):
        return cred.secret.token.strip()
    return ""


def _account_of(credential_ref: str) -> str:
    """Return the per-account label a ref names, or ``""`` for the default ref."""
    ref = (credential_ref or "").strip()
    if not ref or ref.lower() == "default":
        return ""
    account = ref.split(":", 1)[1].strip() if ":" in ref else ref
    if account.lower() in ("", "default"):
        return ""
    return account


def _named_account_env_var(provider: str, account: str) -> str:
    """Build the env var name for a ``<provider>:<account>`` named credential."""
    sanitized = re.sub(r"[^A-Z0-9]", "_", f"{provider}_{account}".upper())
    return f"{_NAMED_CRED_ENV_PREFIX}{sanitized}"


def resolve_argonne_token() -> str:
    """Return a Globus bearer token for the ALCF inference gateway via the Vault.

    Read-only and non-interactive: no stored token → return ``""`` on home vaults
    and let the upstream validator emit the actionable sign-in message. On a site
    vault (``CLIO_VAULT_DIR`` set), expired leases raise :class:`CredentialExpired`
    so revoked/expired credentials fail closed immediately.
    """
    vault = get_vault()
    try:
        cred = vault.get("argonne", min_life=_DEFAULT_MIN_LIFE)
        return _secret_text(cred)
    except CredentialExpired:
        if _is_site_vault():
            raise
        return ""
    except VaultError:
        return ""


def _conversation_key(provider: str) -> str:
    """The key a script gave the conversation in context for ``provider``, else ``""``.

    It comes before a saved one: it is the account the script says its run uses.
    """

    from clio_agent.gact.session_inputs import model_key  # noqa: PLC0415

    return model_key(provider)


def resolve(provider: str, credential_ref: str = "") -> str:
    """Resolve the ``api_key`` for ``provider`` under ``credential_ref``.

    Computed fresh and returned; never writes ``os.environ``.

    Args:
        provider: Runtime provider kind or catalog id (``"openai"``, ``"argonne"``, ...).
        credential_ref: The credential reference (a key, never a secret). Empty
            or ``"<provider>:default"`` selects the default credential.

    Returns:
        The resolved API key / bearer token, or ``""`` when none is available.
    """
    account = _account_of(credential_ref)
    if not account and (own := _conversation_key(provider)):
        return own
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415

    preset = get_provider(provider)
    runtime_kind = preset.provider_kind if preset is not None else provider

    if runtime_kind == "argonne":
        if account:
            return ""
        from clio_agent import config as _config  # noqa: PLC0415

        return _config._resolve_argonne_api_key()

    vault = get_vault()
    site_vault = _is_site_vault()

    if account:
        try:
            cred = vault.get(provider, account=account, min_life=_DEFAULT_MIN_LIFE)
            val = _secret_text(cred)
            if val:
                return val
        except CredentialExpired:
            if site_vault:
                raise
            return ""
        except CredentialMissing:
            pass
        except VaultError:
            if not credential_ref.strip().startswith("managed-server:"):
                return ""
        if credential_ref.strip().startswith("managed-server:"):
            try:
                stored = vault.secret(f"provider-key/{credential_ref.strip()}")
                if stored and stored.strip():
                    return stored.strip()
            except VaultError:
                return ""
        if site_vault or not vault.settings.policy.allow_env_credential_seeding:
            return ""
        return os.environ.get(_named_account_env_var(provider, account), "").strip()

    try:
        cred = vault.get(provider, min_life=_DEFAULT_MIN_LIFE)
        val = _secret_text(cred)
        if val:
            return val
    except CredentialExpired:
        if site_vault:
            raise
        return ""
    except CredentialMissing:
        pass
    except VaultError:
        return ""

    if site_vault or not vault.settings.policy.allow_env_credential_seeding:
        return ""
    env_var = _CLOUD_API_KEY_ENV.get(provider)
    if env_var:
        return os.environ.get(env_var, "").strip()
    return ""


def key_when_open(provider: str) -> str:
    """The key of ``provider`` for a configuration, or ``""`` while no secret can be read.

    A server starts before the person unlocks an encrypted vault, and on a computer whose rules
    leave it no store for secrets. The turn that needs the key resolves it again, and says then
    that the vault is locked or blocked.
    """
    from clio_agent.vault import SecretStoreBlockedError, SecretVaultLockedError  # noqa: PLC0415

    try:
        return resolve(provider, "")
    except (SecretStoreBlockedError, SecretVaultLockedError) as exc:
        logger.info("provider_key_unread provider=%s reason=%s", provider, type(exc).__name__)
        return ""


def boot_credential_stays_current(spec: LMSpec) -> bool:
    """Whether a key captured at bind/boot time may stand in for a fresh resolution.

    Returns ``False`` on site vaults (leases may rotate or be recalled), for
    rotating providers (``argonne``, ``codex``, ``copilot``, ``github``), or
    whenever a credential is stored in the active Vault or the conversation brings its own.
    """
    if _is_site_vault():
        return False
    if spec.provider in _ROTATING_PROVIDERS:
        return False
    provider_id = getattr(spec, "server_id", "") or spec.provider_id or spec.provider
    if _conversation_key(provider_id):
        return False
    return not bool(get_vault().list(provider=provider_id))


class CredentialResolver:
    """Read-only, keyed credential resolver (design §3.2)."""

    def resolve(self, provider: str, credential_ref: str = "") -> str:
        """Resolve the ``api_key`` for ``provider`` under ``credential_ref``."""
        return resolve(provider, credential_ref)
