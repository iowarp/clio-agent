"""
Argonne / ALCF inference-endpoint authentication.

ALCF exposes vLLM-backed model servers (Sophia today; Polaris and
Aurora behind the same gateway) on the public internet at
``https://inference-api.alcf.anl.gov/resource_server/<system>/vllm/v1``.
Access requires a short-lived Globus Auth bearer token tied to a user
identity in an ``anl.gov`` / ``alcf.anl.gov`` domain.

This module is a thin port of the auth flow from
``alcf-agentics-workflow/remoteGlobusToAurora/src/tools/globus_interface.py``.
We kept the upstream client IDs and scope verbatim so existing user
sessions (``~/.globus/app/<client>/<app>/tokens.json``) carry over;
re-running the OAuth flow isn't required when switching from the
ALCF demo workflows to CLIO.

The module is import-safe even when ``globus-sdk`` isn't installed —
all globus calls happen behind ``_require_globus()`` which raises a
``GlobusUnavailable`` with install instructions. CLIO only imports
this file when ``CLIO_LM_PROVIDER=argonne`` (or equivalent), so users
who don't talk to ALCF never need the dep.

Public API:
    get_access_token(force_refresh=False) -> str
        Return a fresh bearer token, triggering OAuth if needed.
    check_auth_status() -> bool
        Cheap probe used by ``/doctor`` / ``GET /health``.
    authenticate(force=False) -> None
        Run the OAuth flow explicitly (e.g. from a TUI button).
    tokens_exist() -> bool
        Whether a stored refresh token exists on disk.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from clio_schemas.secret_storage import CredentialLocationInfo

from clio_agent.secrets import (
    SecretStoreBlockedError,
    SecretVaultLockedError,
    env_credentials_allowed,
    get_secret_store,
)

logger = logging.getLogger("clio_agent.providers.argonne_auth")

_SCOPE_KEY = "provider-oauth/argonne/default"
_ENV_TOKEN_VARS: tuple[str, ...] = ("CLIO_ARGONNE_TOKEN", "ALCF_INFERENCE_TOKEN")

# ---------------------------------------------------------------------------
# Constants — match alcf-agentics-workflow exactly so tokens are shared.
# ---------------------------------------------------------------------------

APP_NAME = "alcf_agentics_workflow"
AUTH_CLIENT_ID = "58fdd3bc-e1c3-4ce5-80ea-8d6b87cfb944"
GATEWAY_CLIENT_ID = "681c10cc-f684-4540-bcd7-0b4df3bc26ef"
GATEWAY_SCOPE = f"https://auth.globus.org/scopes/{GATEWAY_CLIENT_ID}/action_all"
#: ALCF's Globus session policy, as the official helper requests it
#: (argonne-lcf/inference-endpoints ``inference_auth_token.py``, "adding
#: policy", 2025-11): a token from a session that does not satisfy it is
#: refused by the gateway ("Permission denied from internal policies"). The
#: policy is also what limits sign-in to ALCF-accepted identities.
ALCF_SESSION_POLICIES = ["83732ff2-9c42-4548-b5ce-17e498c84f6a"]


def _session_requirements() -> dict[str, Any]:
    """The Globus session requirement every ALCF login asks for.

    Exactly one ``session_required_*`` parameter: Globus Auth refuses an
    authorize request carrying both ``session_required_single_domain`` and
    ``session_required_policies`` ("At most one session parameter can be
    specified", BAD_REQUEST). Like the official helper, only the ALCF policy
    is requested.
    """
    return {"session_required_policies": list(ALCF_SESSION_POLICIES)}


TOKENS_PATH = os.path.join(
    os.path.expanduser("~"),
    ".globus",
    "app",
    AUTH_CLIENT_ID,
    APP_NAME,
    "tokens.json",
)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class GlobusUnavailable(RuntimeError):
    """Raised when ``globus-sdk`` is not importable.

    Surfacing this as its own type lets the agent / TUI render a
    helpful "pip install clio-agent[argonne]" hint instead of a bare
    ``ModuleNotFoundError``.
    """


#: User-facing copy for the generic install route (never the raw CLI
#: pip-install hint from :func:`_require_globus` -- that stays in the
#: diagnostic detail, not the primary message).
ARGONNE_NOT_INSTALLED_MESSAGE = "ALCF sign-in support is not installed on the connected agent."
ARGONNE_INSTALL_FAILED_MESSAGE = (
    "CLIO could not install ALCF sign-in support. Check the connected agent's "
    "internet connection and try again."
)


class GlobusAuthError(RuntimeError):
    """Auth flow failed (bad domain, network, expired refresh, …)."""


@dataclass(frozen=True)
class PendingAuthentication:
    """Browser authorization flow waiting for its one-time Globus code."""

    flow_id: str
    authorization_url: str


@dataclass
class _PendingAuthenticationState:
    client: Any
    expires_at: float


_AUTH_FLOW_TTL_SECONDS = 15 * 60
_pending_authentications: dict[str, _PendingAuthenticationState] = {}
#: Flows whose code exchange succeeded, kept (flow id -> expiry) so ``status``
#: can say ``complete`` for exactly those -- never for an unknown flow.
_finished_authentications: dict[str, float] = {}
_pending_authentications_lock = threading.Lock()

#: The plain reason ``status`` gives for a flow it is not running and never finished.
FLOW_NOT_FOUND_REASON = "This ALCF sign-in is no longer open. Start sign-in again."


# ---------------------------------------------------------------------------
# Lazy globus-sdk loader
# ---------------------------------------------------------------------------


def _require_globus() -> Any:
    try:
        import globus_sdk  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depends on env
        raise GlobusUnavailable(
            "Argonne / ALCF provider requires the 'globus-sdk' package. "
            "Install with:  pip install 'clio-agent[argonne]'  "
            "(or:  pip install globus-sdk )."
        ) from exc
    return globus_sdk


def _domain_error_handler(app: Any, error: Any, *, allow_interactive: bool = True) -> None:
    """Force the user back through OAuth into an ALCF-allowed domain.

    Globus authorises arbitrary identity providers, but ALCF's
    inference gateway only honours ``anl.gov`` / ``alcf.anl.gov``
    identities. Re-driving login with the ALCF session policy
    (:func:`_session_requirements`) keeps the user from picking, e.g., a
    personal Google identity that the gateway will then 403.

    When ``allow_interactive`` is ``False`` (passive probes such as
    ``check_auth_status`` / the handshake), we must never pop a browser:
    instead we raise :class:`GlobusAuthError` with a structured
    ``reason=argonne_login_required`` so the caller can report
    "login required" rather than block the server on an interactive flow.
    """
    if not allow_interactive:
        logger.warning(
            "Globus auth error %r — interactive login disabled (reason=argonne_login_required)",
            error,
        )
        raise GlobusAuthError(
            "argonne login required: interactive Globus login is disabled for "
            "passive probes (reason=argonne_login_required)"
        )
    _require_globus()
    from globus_sdk.gare import GlobusAuthorizationParameters  # type: ignore[import-not-found]

    logger.warning("Globus auth error %r — re-running login flow", error)
    auth_params = GlobusAuthorizationParameters(**_session_requirements())
    app.login(auth_params=auth_params)


# ---------------------------------------------------------------------------
# UserApp construction
# ---------------------------------------------------------------------------


def _load_stored_argonne_map() -> dict[str, dict[str, Any]]:
    import json  # noqa: PLC0415

    from clio_agent.grants import get_local_issuer  # noqa: PLC0415

    store = get_secret_store()
    try:
        raw = get_local_issuer(store).acquire_local_secret(
            "argonne",
            secret_key=_SCOPE_KEY,
            resource="argonne:inference",
            resource_server=GATEWAY_CLIENT_ID,
        )
    except (SecretStoreBlockedError, SecretVaultLockedError):
        return {}
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except ValueError:
        return {}
    if isinstance(loaded, dict):
        # Accept either flat ``{rs: {...}}`` or legacy Globus ``{"by_resource_server": ...}``
        by_rs = loaded.get("by_resource_server")
        if isinstance(by_rs, dict):
            return {str(k): dict(v) for k, v in by_rs.items() if isinstance(v, dict)}
        return {str(k): dict(v) for k, v in loaded.items() if isinstance(v, dict)}
    return {}


def _save_stored_argonne_map(by_rs: dict[str, dict[str, Any]]) -> None:
    import json  # noqa: PLC0415

    store = get_secret_store()
    if not by_rs:
        store.delete_secret(_SCOPE_KEY)
        return
    exp: float | None = None
    gw = by_rs.get(GATEWAY_CLIENT_ID)
    if isinstance(gw, dict) and isinstance(gw.get("expires_at_seconds"), (int, float)):
        exp = float(gw["expires_at_seconds"])
    payload = json.dumps(by_rs, separators=(",", ":"), sort_keys=True)
    store.set_secret(
        _SCOPE_KEY,
        payload,
        metadata={
            "provider": "argonne",
            "export_class": "access_token_only",
            "expires_at": exp,
            "label": "Argonne / ALCF Globus OAuth",
        },
    )


def _build_token_storage(globus_sdk: Any) -> Any:
    """Return a Globus ``TokenStorage`` backed by CLIO's :class:`SecretStore`."""
    from globus_sdk.token_storage import (  # type: ignore[import-not-found]
        TokenStorage,
        TokenStorageData,
    )

    class _SecretStoreGlobusTokenStorage(TokenStorage):
        def __init__(self) -> None:
            super().__init__(namespace="DEFAULT")

        def store_token_data_by_resource_server(self, token_data_by_resource_server: Any) -> None:
            current = _load_stored_argonne_map()
            for rs, td in token_data_by_resource_server.items():
                if hasattr(td, "to_dict"):
                    current[str(rs)] = dict(td.to_dict())
                elif isinstance(td, dict):
                    current[str(rs)] = dict(td)
            _save_stored_argonne_map(current)

        def get_token_data_by_resource_server(self) -> dict[str, Any]:
            raw_map = _load_stored_argonne_map()
            out: dict[str, Any] = {}
            for rs, item in raw_map.items():
                try:
                    out[rs] = TokenStorageData.from_dict(item)
                except Exception:  # noqa: BLE001
                    continue
            return out

        def remove_token_data(self, resource_server: str) -> bool:
            current = _load_stored_argonne_map()
            if resource_server not in current:
                return False
            del current[resource_server]
            _save_stored_argonne_map(current)
            return True

    return _SecretStoreGlobusTokenStorage()


def _build_user_app(force: bool = False, *, allow_interactive: bool = True) -> Any:
    """Instantiate (and optionally re-login) the Globus ``UserApp``.

    Tokens are persisted in CLIO's :class:`SecretStore` via a custom Globus
    ``TokenStorage`` adapter instead of plaintext ``~/.globus/app/.../tokens.json``.
    """
    globus_sdk = _require_globus()
    from globus_sdk.gare import GlobusAuthorizationParameters  # type: ignore[import-not-found]

    class _Handler:
        def __call__(self, app: Any, error: Any) -> None:
            _domain_error_handler(app, error, allow_interactive=allow_interactive)

    app = globus_sdk.UserApp(
        APP_NAME,
        client_id=AUTH_CLIENT_ID,
        scope_requirements={GATEWAY_CLIENT_ID: [GATEWAY_SCOPE]},
        config=globus_sdk.GlobusAppConfig(
            request_refresh_tokens=True,
            token_storage=_build_token_storage(globus_sdk),
            token_validation_error_handler=_Handler(),
        ),
    )

    if force:
        auth_params = GlobusAuthorizationParameters(**_session_requirements())
        app.login(auth_params=auth_params)

    return app


def _get_authorizer(force: bool = False, *, allow_interactive: bool = True) -> Any:
    """Return a ``RefreshTokenAuthorizer`` bound to the gateway scope."""
    app = _build_user_app(force=force, allow_interactive=allow_interactive)
    return app.get_authorizer(GATEWAY_CLIENT_ID)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def token_paths() -> tuple[str, ...]:
    """Return token paths used by Globus SDK versions on supported platforms."""
    paths = [
        Path(TOKENS_PATH),
    ]
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            paths.append(
                Path(local_app_data) / "globus" / "app" / AUTH_CLIENT_ID / APP_NAME / "tokens.json"
            )
    else:
        xdg_data_home = os.environ.get("XDG_DATA_HOME", "").strip()
        if xdg_data_home:
            paths.append(
                Path(xdg_data_home) / "globus" / "app" / AUTH_CLIENT_ID / APP_NAME / "tokens.json"
            )
        paths.append(
            Path.home()
            / ".local"
            / "share"
            / "globus"
            / "app"
            / AUTH_CLIENT_ID
            / APP_NAME
            / "tokens.json"
        )

    seen: set[str] = set()
    out: list[str] = []
    for path in paths:
        resolved = str(path)
        if resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return tuple(out)


def _active_remote_argonne_session() -> Any | None:
    """Return the active ``RemoteGrantSession`` when it covers ALCF/Argonne."""
    from clio_agent.grants.remote_broker import (  # noqa: PLC0415
        get_active_remote_grant_session,
    )

    remote = get_active_remote_grant_session()
    if remote is not None and remote.covers_provider("argonne"):
        return remote
    return None


def acquire_remote_argonne_token() -> str | None:
    """Acquire a short-lived ALCF gateway bearer token from an active remote grant.

    Returns ``None`` when no remote grant covers Argonne. Propagates
    :class:`GrantError` directly when the grant is revoked, expired, or
    unavailable so callers fail closed without falling back to stale tokens.
    """
    remote = _active_remote_argonne_session()
    if remote is None:
        return None
    resp = remote.acquire_provider_credential("argonne", resource_server=GATEWAY_CLIENT_ID)
    return resp.credential.strip()


def tokens_exist() -> bool:
    """Whether stored ALCF tokens exist in the active ``SecretStore`` (or remote grant)."""
    remote = _active_remote_argonne_session()
    if remote is not None:
        return not remote.revoked
    from clio_agent.grants import get_local_issuer  # noqa: PLC0415

    store = get_secret_store()
    if store.get_metadata(_SCOPE_KEY) is not None:
        return True
    try:
        if get_local_issuer(store).acquire_local_secret(
            "argonne",
            secret_key=_SCOPE_KEY,
            resource="argonne:inference",
        ):
            return True
    except (SecretStoreBlockedError, SecretVaultLockedError):
        return False
    return any(os.path.isfile(path) for path in token_paths())


def env_token_var(*, respect_policy: bool = True) -> str:
    """Return the ALCF environment variable supplying a bearer token, or ``""``."""
    if respect_policy and not env_credentials_allowed():
        return ""
    for var in _ENV_TOKEN_VARS:
        if os.environ.get(var, "").strip():
            return var
    return ""


def credential_location() -> CredentialLocationInfo:
    """Return non-secret provenance describing where ALCF credentials come from."""
    remote = _active_remote_argonne_session()
    if remote is not None:
        return remote.location_for("argonne")
    store = get_secret_store()
    # An environment token wins outright over stored Globus tokens when policy allows it.
    return store.location_for_or_env(_SCOPE_KEY, env_var=env_token_var(respect_policy=False))


def readiness() -> tuple[str, str, bool]:
    """Return ``(status, status_message, is_authenticated)`` for an ALCF preset.

    The one place this is computed (mirrors ``_codex_readiness`` /
    ``_claude_code_readiness`` living beside their own providers): an active
    remote grant or env token wins outright (without requiring ``globus-sdk``
    on remote compute nodes); otherwise missing the 'argonne' extra is
    ``install_required``, then no stored token or a stored token that fails to
    refresh is ``auth_required``, else ``ready``.
    """
    remote = _active_remote_argonne_session()
    if remote is not None:
        from clio_agent.grants.errors import GrantError  # noqa: PLC0415

        try:
            tok = acquire_remote_argonne_token()
        except GrantError as exc:
            site = str(exc.detail.get("target_site") or remote.grant.target_site or "")
            return (
                "auth_required",
                exc.format_user_message(provider_label="ALCF Sophia", target_site=site),
                False,
            )
        if tok:
            return "ready", f"ALCF grant active on {remote.grant.target_site}", True
        return "auth_required", "ALCF remote grant returned no access token", False
    if env_token_var():
        return "ready", "ALCF token present in environment", True
    if not sdk_available():
        from clio_agent.providers.support_restore import missing_support_status  # noqa: PLC0415

        return (*missing_support_status("argonne"), False)
    if not tokens_exist():
        return "auth_required", "no Globus token stored; authenticate ALCF before connecting", False
    if check_auth_status():
        return "ready", "Globus token validated", True
    return (
        "auth_required",
        "stored Globus token could not be refreshed; authenticate ALCF",
        False,
    )


def sdk_available() -> bool:
    """Whether the 'argonne' extra (globus-sdk) is importable right now.

    A cheap ``find_spec`` check, never an import -- callers that need the
    module itself still go through :func:`_require_globus`. The ONE place
    this is checked from, so a provider-status computation and an auth-state
    computation can never quietly disagree about whether ALCF needs Install.
    """
    return importlib.util.find_spec("globus_sdk") is not None


def sign_out() -> None:
    """Revoke and delete every stored ALCF Globus token.

    ``UserApp.logout()`` (globus-sdk >= 4.x) revokes both the access and
    refresh token for each resource server it finds stored, then removes
    them from token storage -- the SDK's own documented sign-out primitive
    (never a hand-rolled "delete the JSON file" that skips revocation).
    Idempotent: it only acts on resource servers it actually finds token
    data for, so calling this with nothing stored (already signed out, or
    never signed in) does nothing and never raises.

    A revoke call that fails (network down, Globus unreachable) must not
    leave a locally "still signed in" credential behind, so the on-disk
    token file(s) are removed unconditionally afterward regardless of
    whether ``logout()`` completed cleanly -- and unconditionally when the
    'argonne' extra itself isn't installed (there is then no client to
    revoke through, but the stale file must still go).
    """
    try:
        app = _build_user_app(force=False, allow_interactive=False)
    except GlobusUnavailable:
        app = None
    if app is not None:
        try:
            app.logout()
        except Exception as exc:  # noqa: BLE001 - best-effort revoke, deletion still proceeds
            logger.warning("ALCF token revocation failed (removing local tokens anyway): %s", exc)
    else:
        # Even without globus-sdk installed, attempt direct RFC 7009 revocation
        # of any tokens held in SecretStore before purging them.
        stored_map = _load_stored_argonne_map()
        if stored_map:
            from clio_agent.secrets.revocation import revoke_globus_bundle  # noqa: PLC0415

            for rs_tokens in stored_map.values():
                try:
                    revoke_globus_bundle(rs_tokens, client_id=AUTH_CLIENT_ID)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("ALCF fallback revocation failed: %s", exc)
    try:
        store = get_secret_store()
        store.delete_secret(_SCOPE_KEY)
        from clio_agent.grants import get_local_issuer  # noqa: PLC0415

        get_local_issuer(store).revoke_all_for_provider("globus", reason="provider_sign_out")
        get_local_issuer(store).revoke_all_for_provider("argonne", reason="provider_sign_out")
    except (SecretStoreBlockedError, SecretVaultLockedError):
        pass
    except Exception:  # noqa: BLE001
        pass
    for path in token_paths():
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def get_access_token(force_refresh: bool = False, *, allow_interactive: bool = True) -> str:
    """Return a valid bearer token for the ALCF inference gateway.

    Args:
        force_refresh: Re-drive OAuth even if a stored token exists.
            Use after an explicit logout or when the user reports a
            403 they suspect is auth-related.
        allow_interactive: When ``False`` (passive probes: health /
            doctor / handshake), an expired refresh token raises
            :class:`GlobusAuthError` with ``reason=argonne_login_required``
            instead of blocking on an interactive Globus login.

    Raises:
        GlobusUnavailable: ``globus-sdk`` isn't installed.
        GlobusAuthError: OAuth flow failed (bad creds, network, …) or a
            passive probe needs an interactive login.
    """
    remote_tok = acquire_remote_argonne_token()
    if remote_tok is not None:
        return remote_tok
    try:
        authorizer = _get_authorizer(force=force_refresh, allow_interactive=allow_interactive)
        # ensure_valid_token refreshes silently when within the
        # refresh-token lifetime; otherwise it triggers the
        # token_validation_error_handler we registered above.
        authorizer.ensure_valid_token()
        return authorizer.access_token
    except GlobusUnavailable:
        raise
    except Exception as exc:
        raise GlobusAuthError(f"Failed to obtain ALCF access token: {exc}") from exc


def check_auth_status() -> bool:
    """True when we can mint a token without prompting the user.

    Used by ``/doctor`` and ``GET /health`` so the TUI can render a
    "ALCF auth: ok / login required" badge without forcing every
    health check to spawn a browser.
    """
    if _active_remote_argonne_session() is not None:
        try:
            return bool(acquire_remote_argonne_token())
        except Exception:  # noqa: BLE001
            return False
    try:
        if not tokens_exist():
            return False
        authorizer = _get_authorizer(force=False, allow_interactive=False)
        authorizer.ensure_valid_token()
        return True
    except GlobusUnavailable:
        return False
    except Exception as exc:  # noqa: BLE001 - auth probe failures are non-fatal
        logger.info("ALCF auth probe failed: %s", exc)
        return False


def begin_authentication(*, force_login: bool = False) -> PendingAuthentication:
    """Start a remote-safe Globus login and return its browser URL.

    The login client remains on the agent because its PKCE verifier is required
    to exchange the authorization code.  Only an opaque flow id and the public
    Globus URL cross the desktop API boundary.

    ``force_login`` sets Globus Auth's own ``prompt=login`` (globus-sdk >= 4.x,
    verified live: ``NativeAppAuthClient.oauth2_get_authorize_url`` takes
    ``prompt: Literal['login']``), which makes Globus require a fresh
    interactive login even if the browser still carries an existing Globus
    session cookie. This is the ONE action for
    ``argonne_reauthentication_required`` ("Sign in again"): re-using a stale
    browser session would silently reproduce the same rejected credential.
    """
    globus_sdk = _require_globus()
    client = globus_sdk.NativeAppAuthClient(
        AUTH_CLIENT_ID,
        app_name=APP_NAME,
    )
    client.oauth2_start_flow(
        requested_scopes=[GATEWAY_SCOPE, "openid"],
        refresh_tokens=True,
        prefill_named_grant=APP_NAME,
    )
    authorize_kwargs: dict[str, Any] = _session_requirements()
    if force_login:
        authorize_kwargs["prompt"] = "login"
    authorization_url = client.oauth2_get_authorize_url(**authorize_kwargs)
    flow_id = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _pending_authentications_lock:
        expired = [
            candidate
            for candidate, state in _pending_authentications.items()
            if state.expires_at <= now
        ]
        for candidate in expired:
            _pending_authentications.pop(candidate, None)
        _pending_authentications[flow_id] = _PendingAuthenticationState(
            client=client,
            expires_at=now + _AUTH_FLOW_TTL_SECONDS,
        )
    logger.info(
        "alcf sign-in: reason=argonne_auth_flow_started flow=%s force_login=%s",
        flow_id[:6],
        force_login,
    )
    return PendingAuthentication(flow_id=flow_id, authorization_url=authorization_url)


def flow_status(flow_id: str) -> tuple[str, str]:
    """``(state, reason)`` of one :func:`begin_authentication` flow.

    Used by the generic provider sign-in API's ``status`` action. ALCF's flow
    has no async background half: ``pending`` means "still awaiting
    :func:`complete_authentication`" (including after a rejected code, which
    may be pasted again), ``complete`` means that flow's code exchange stored
    its tokens, and anything else -- an unknown, expired or empty flow id --
    is ``failed`` with :data:`FLOW_NOT_FOUND_REASON`, never a false
    ``complete``.
    """
    key = flow_id.strip()
    now = time.monotonic()
    with _pending_authentications_lock:
        state = _pending_authentications.get(key)
        finished_until = _finished_authentications.get(key, 0.0)
    if state is not None and state.expires_at > now:
        return "pending", ""
    if finished_until > now:
        return "complete", ""
    return "failed", FLOW_NOT_FOUND_REASON


def complete_authentication(flow_id: str, authorization_code: str) -> None:
    """Exchange a browser authorization code and persist refresh tokens.

    Args:
        flow_id: Opaque id returned by :func:`begin_authentication`.
        authorization_code: One-time code displayed by Globus Auth.

    Raises:
        GlobusAuthError: The flow expired, the code is invalid, or token storage
            failed.
    """
    normalized_flow_id = flow_id.strip()
    normalized_code = authorization_code.strip()
    if not normalized_flow_id or not normalized_code:
        raise GlobusAuthError("The Globus authorization code is required.")

    with _pending_authentications_lock:
        state = _pending_authentications.pop(normalized_flow_id, None)
    if state is None or state.expires_at <= time.monotonic():
        raise GlobusAuthError("This Globus sign-in expired. Start sign-in again.")

    try:
        response = state.client.oauth2_exchange_code_for_tokens(normalized_code)
        # The SAME token store every reader uses (discovery's passive lookup and
        # the runtime refresh both go through ``_build_user_app``), so the token
        # this flow stores is exactly the one the next catalog probe sends.
        app = _build_user_app(force=False, allow_interactive=False)
        app.token_storage.store_token_response(response)
        authorizer = app.get_authorizer(GATEWAY_CLIENT_ID)
        authorizer.ensure_valid_token()
    except Exception as exc:
        # A mistyped or already-used code leaves the flow open: its PKCE
        # verifier is still valid, so the person can paste again.
        with _pending_authentications_lock:
            _pending_authentications[normalized_flow_id] = state
        logger.warning(
            "alcf sign-in: reason=argonne_auth_exchange_failed flow=%s error=%s",
            normalized_flow_id[:6],
            type(exc).__name__,
        )
        if getattr(exc, "http_status", None) == 400 and "invalid_grant" in str(exc).lower():
            raise GlobusAuthError(
                "This Globus sign-in code has expired or was already used. "
                "Start sign-in over to get a fresh code."
            ) from exc
        raise GlobusAuthError(f"Could not complete ALCF sign-in: {exc}") from exc
    with _pending_authentications_lock:
        _finished_authentications[normalized_flow_id] = time.monotonic() + _AUTH_FLOW_TTL_SECONDS
    # Presence and scopes only -- never a token value.
    by_server = getattr(response, "by_resource_server", None) or {}
    logger.info(
        "alcf sign-in: reason=argonne_auth_flow_completed flow=%s resource_servers=%s scopes=%s",
        normalized_flow_id[:6],
        sorted(by_server),
        sorted(str(data.get("scope", "")) for data in by_server.values()),
    )


def authenticate(force: bool = False) -> None:
    """Run the OAuth flow explicitly. Wired to the CLI ``/argonne login``
    command (and equivalent TUI button). On a fresh machine this
    prints a URL the user must visit; on machines that already have
    tokens it validates or refreshes the gateway access token unless
    ``force=True`` redrives the interactive Globus login first."""
    get_access_token(force_refresh=force)


# ---------------------------------------------------------------------------
# Standalone CLI — same contract as the alcf-agentics-workflow script,
# so existing operator runbooks ('python -m … authenticate') keep working.
# ---------------------------------------------------------------------------


def _main() -> None:  # pragma: no cover - thin CLI wrapper
    import argparse

    parser = argparse.ArgumentParser(
        prog="clio-agent.providers.argonne_auth",
        description="Globus auth helper for the ALCF inference gateway",
    )
    parser.add_argument(
        "action",
        choices=["authenticate", "get-access-token", "status"],
    )
    parser.add_argument("-f", "--force", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    from clio_agent.runtime.console_encoding import ensure_utf8_console  # noqa: PLC0415

    ensure_utf8_console()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s | %(message)s",
    )

    if args.action == "authenticate":
        authenticate(force=args.force)
        print("ALCF access token validated.")
    elif args.action == "get-access-token":
        if not tokens_exist():
            raise SystemExit("No tokens on disk; run 'authenticate' first.")
        print(get_access_token(force_refresh=args.force))
    elif args.action == "status":
        ok = check_auth_status()
        print("ok" if ok else "login required")
        raise SystemExit(0 if ok else 1)


if __name__ == "__main__":  # pragma: no cover
    _main()
