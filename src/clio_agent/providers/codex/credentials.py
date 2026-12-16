"""Durable Codex OAuth credential store (A.4).

One credential per machine, owned by CLIO end to end. CLIO never WRITES the Codex
CLI's ``$CODEX_HOME/auth.json`` (default ``~/.codex``); without a CLIO sign-in the
direct transport authenticates with that CLI login instead, read (and refreshed under
the CLI's own lock) by lm15 -- :func:`codex_cli_auth_path` is the one place the path
is resolved, so ``CODEX_HOME`` is honoured everywhere. Persistence reuses
:class:`clio_agent.tools.atomic_json_store.AtomicJsonFileStore` (0600, atomic
write-before-use) rather than duplicating that dance.

Refresh is proactive (under :data:`~clio_agent.providers.codex.constants.REFRESH_MARGIN_MS`
remaining) and on a 401, guarded by a lock so concurrent sessions never race a
refresh_token exchange — refresh tokens rotate, so a lost write means the user
has to sign in again. Never log tokens: only the typed reason strings below
ever reach a log line.
"""

from __future__ import annotations

import json
import os
import threading
import time
from importlib import import_module
from pathlib import Path

from clio_schemas.secret_storage import CredentialLocationInfo

from clio_agent import paths
from clio_agent.providers.codex import constants as c
from clio_agent.providers.codex.errors import (
    CODEX_LOGIN_EXPIRED_MESSAGE,
    CodexCredentialMissingError,
    CodexRefreshFailedError,
)
from clio_agent.providers.codex.login_flow import CodexCredential
from clio_agent.providers.codex.oauth import (
    OAuthError,
    decode_account_id,
)
from clio_agent.providers.codex.oauth import (
    refresh_token as _refresh_token_request,
)
from clio_agent.secrets import (
    SecretStore,
    SecretStoreBlockedError,
    SecretVaultLockedError,
    get_secret_store,
    migrate_legacy_secrets,
)

__all__ = ["CodexCredentialStore"]

_FILE_BASENAME = "codex_credential.json"
_SCOPE_KEY = "provider-oauth/codex/default"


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


class CodexCredentialStore:
    """Load, persist, refresh, and delete the machine's Codex credential."""

    def __init__(self, *, path: Path | None = None) -> None:
        self._explicit_path = path
        self._refresh_lock = threading.Lock()

    def _secret_store(self) -> SecretStore:
        store, legacy_path = _resolve_store(self._explicit_path)
        if legacy_path.is_file():
            migrate_legacy_secrets(store, config_dir=legacy_path.parent.parent)
        return store

    def load(self) -> CodexCredential | None:
        """Return the stored credential, or ``None`` when never signed in / logged out."""
        from clio_agent.grants import get_local_issuer  # noqa: PLC0415

        store = self._secret_store()
        try:
            payload = get_local_issuer(store).acquire_local_secret(
                "codex",
                secret_key=_SCOPE_KEY,
                resource="model:codex",
                min_ttl_s=max(0, int(c.REFRESH_MARGIN_MS // 1000)),
            )
        except (SecretStoreBlockedError, SecretVaultLockedError):
            return None
        if not payload:
            return None
        try:
            raw = json.loads(payload)
        except ValueError:
            return None
        if not isinstance(raw, dict):
            return None
        credential = CodexCredential.from_dict(raw)
        if not credential.access_token or not credential.refresh_token or not credential.account_id:
            return None
        return credential

    def save(self, credential: CodexCredential) -> None:
        """Persist ``credential``, atomically replacing any previous one."""
        store = self._secret_store()
        payload = json.dumps(credential.to_dict(), separators=(",", ":"), sort_keys=True)
        store.set_secret(
            _SCOPE_KEY,
            payload,
            metadata={
                "provider": "codex",
                "account_id": credential.account_id,
                "export_class": "access_token_only",
                "expires_at": float(credential.expires_at_ms) / 1000.0,
                "label": "Codex OAuth",
            },
        )

    def logout(self) -> None:
        """Delete the stored CLIO Codex credential (leaves ``~/.codex/auth.json`` untouched)."""
        store = self._secret_store()
        store.delete_secret(_SCOPE_KEY)
        try:
            from clio_agent.grants import get_local_issuer  # noqa: PLC0415

            get_local_issuer(store).revoke_all_for_provider("codex", reason="provider_sign_out")
        except Exception:  # noqa: BLE001
            pass

    def location(self) -> CredentialLocationInfo:
        """Return non-secret provenance for the active Codex credential."""
        from clio_agent.grants.remote_broker import (  # noqa: PLC0415
            get_active_remote_grant_session,
        )

        remote = get_active_remote_grant_session()
        if remote is not None and remote.covers_provider("codex"):
            return remote.location_for("codex")
        store = self._secret_store()
        if self.is_signed_in():
            return store.location_for(_SCOPE_KEY)
        if codex_cli_signed_in():
            return CredentialLocationInfo(
                backend="external_cli",
                store_label="Codex CLI",
                scope=str(codex_cli_auth_path()),
                locked=False,
                policy_locked=store.posture().policy_locked,
            )
        return store.location_for(_SCOPE_KEY)

    def is_signed_in(self) -> bool:
        return self.load() is not None

    def _needs_refresh(self, credential: CodexCredential) -> bool:
        return credential.expires_at_ms - int(time.time() * 1000) < c.REFRESH_MARGIN_MS

    def get_valid_credential(self, *, force_refresh: bool = False) -> CodexCredential:
        """Return a credential with a live access token, refreshing proactively.

        Args:
            force_refresh: Refresh unconditionally (used after a 401).

        Raises:
            CodexCredentialMissingError: no stored credential.
            CodexRefreshFailedError: the stored credential needed a refresh
                and the refresh request itself was rejected -- the caller
                should mark the credential invalid and ask the user to sign
                in again (A.4/A.7).
        """

        credential = self.load()
        if credential is None:
            raise CodexCredentialMissingError()
        if not force_refresh and not self._needs_refresh(credential):
            return credential
        return self._refresh(credential, force=force_refresh)

    def _refresh(self, credential: CodexCredential, *, force: bool = False) -> CodexCredential:
        """Refresh under a lock; a racing caller sees the winner's fresh token, not a second exchange.

        ``force`` skips the "someone already refreshed while we waited for the
        lock" short-circuit -- a 401 means the access token was rejected NOW,
        which is independent of ``expires_at_ms`` (a revoked-but-not-yet-expired
        credential), so :meth:`mark_invalid_after_401` must always exchange the
        refresh token at least once, never silently hand back the same stale
        access token.
        """

        with self._refresh_lock:
            # Re-check after acquiring the lock: another thread may already have
            # refreshed (and persisted a new refresh_token) while this one waited.
            current = self.load() or credential
            if not force and not self._needs_refresh(current):
                return current
            try:
                tokens = _refresh_token_request(current.refresh_token)
                account_id = decode_account_id(tokens.access_token)
            except OAuthError as exc:
                raise CodexRefreshFailedError(
                    "The Codex sign-in has expired and could not be renewed: sign in to Codex "
                    f"again in Settings > Providers ({exc})"
                ) from exc
            refreshed = CodexCredential(
                access_token=tokens.access_token,
                refresh_token=tokens.refresh_token,
                expires_at_ms=int(time.time() * 1000) + tokens.expires_in * 1000,
                account_id=account_id,
            )
            # Write the new access/refresh pair atomically BEFORE it is used
            # anywhere else -- refresh tokens rotate, so a lost write here
            # means the user has to log in again (A.4).
            self.save(refreshed)
            return refreshed

    def mark_invalid_after_401(self) -> CodexCredential:
        """Force a refresh after the backend rejected the current access token with a 401."""

        return self.get_valid_credential(force_refresh=True)


# --------------------------------------------------------------------------- #
# The direct transport's sign-in: CLIO's own, else the local Codex CLI login     #
# --------------------------------------------------------------------------- #
def codex_cli_auth_path() -> Path:
    """The Codex CLI's login file (``$CODEX_HOME/auth.json``, default ``~/.codex``)."""
    home = os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")
    return Path(home) / "auth.json"


def codex_cli_signed_in() -> bool:
    """Whether the local Codex CLI login carries an access token and an account id."""
    try:
        tokens = json.loads(codex_cli_auth_path().read_text(encoding="utf-8")).get("tokens") or {}
    except (OSError, ValueError):
        return False
    return bool(tokens.get("access_token") and tokens.get("account_id"))


_REMOTE_CODEX_REVOCATION_WIRED: set[int] = set()


def remote_grant_codex_credential() -> tuple[str, str]:
    """Acquire ``(access_token, account_id)`` from an active remote grant.

    Subscribes kept WebSocket teardown to the remote grant's revocation signal
    and fails closed with :class:`CodexCredentialMissingError` carrying the
    typed grant error code (e.g. ``grant_revoked``) when revoked.
    """
    from clio_agent.grants.errors import GrantError  # noqa: PLC0415
    from clio_agent.grants.remote_broker import (  # noqa: PLC0415
        get_active_remote_grant_session,
    )

    remote = get_active_remote_grant_session()
    if remote is None or not remote.covers_provider("codex"):
        raise CodexCredentialMissingError()
    rid = id(remote)
    if rid not in _REMOTE_CODEX_REVOCATION_WIRED:
        _REMOTE_CODEX_REVOCATION_WIRED.add(rid)

        def _teardown(_push: object) -> None:
            from clio_agent.providers.codex.direct_engine import close_all  # noqa: PLC0415

            close_all()

        remote.on_revoked(_teardown)
    resp = remote.acquire_provider_credential("codex")
    token = (resp.credential or "").strip()
    if not token:
        raise GrantError(
            "provider_credential_unavailable",
            "Remote grant returned an empty Codex token.",
            detail={
                "grant_id": remote.grant.grant_id,
                "provider_id": "codex",
                "target_site": remote.grant.target_site,
            },
        )
    account_id = ""
    for k, v in (resp.headers or {}).items():
        if k.lower() == "chatgpt-account-id":
            account_id = str(v).strip()
            break
    return token, account_id


def direct_signed_in(store: CodexCredentialStore | None = None) -> bool:
    """Whether Codex direct can authenticate: remote grant, CLIO sign-in, or Codex CLI."""
    from clio_agent.grants.remote_broker import (  # noqa: PLC0415
        get_active_remote_grant_session,
    )

    remote = get_active_remote_grant_session()
    if remote is not None and remote.covers_provider("codex"):
        return bool(remote.connected and not remote.revoked)
    return (store or CodexCredentialStore()).is_signed_in() or codex_cli_signed_in()


def _direct_headers(token: str, account_id: str | None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if account_id:
        headers["chatgpt-account-id"] = account_id
    return headers


def direct_auth_headers(store: CodexCredentialStore | None = None) -> dict[str, str]:
    """``Authorization`` and ``chatgpt-account-id`` for a Codex backend request.

    CLIO's own sign-in is refreshed here; the Codex CLI login is read and refreshed by
    lm15 (which writes it back under the CLI's own lock) -- CLIO never rotates the CLI's
    refresh token itself.

    Raises:
        CodexCredentialMissingError: neither sign-in exists.
        CodexRefreshFailedError: the sign-in expired and could not be renewed.
    """
    from clio_agent.grants.remote_broker import (  # noqa: PLC0415
        get_active_remote_grant_session,
    )

    remote = get_active_remote_grant_session()
    if remote is not None and remote.covers_provider("codex"):
        return _direct_headers(*remote_grant_codex_credential())
    store = store or CodexCredentialStore()
    if store.is_signed_in():
        credential = store.get_valid_credential()
        return _direct_headers(credential.access_token, credential.account_id)
    if not codex_cli_signed_in():
        raise CodexCredentialMissingError()
    from clio_agent.gact.server_boot import ensure_dspy_preloaded  # noqa: PLC0415

    ensure_dspy_preloaded()
    from dspy.lm15 import AuthError

    # As in sse_wire, keep the typed vendor subpackage out of the untyped public import graph.
    auth = import_module("dspy._vendor.lm15.auth")
    try:
        cli = auth.get_codex_cli_access_token(codex_cli_auth_path())
    except AuthError as exc:
        # The CLI login expired and could not be renewed (revoked, or signed out elsewhere).
        raise CodexRefreshFailedError(CODEX_LOGIN_EXPIRED_MESSAGE) from exc
    return _direct_headers(cli.access_token, cli.account_id)
