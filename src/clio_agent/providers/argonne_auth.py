"""Argonne / ALCF inference-endpoint authentication backed by CLIO's Vault.

ALCF exposes vLLM-backed model servers (Sophia, Polaris, Aurora) at
``https://inference-api.alcf.anl.gov/resource_server/<system>/vllm/v1``.
Access requires a short-lived Globus Auth bearer token tied to an ALCF-accepted
identity. Token persistence, renewal, and revocation live in
:class:`clio_agent.vault.Vault`; this module owns the Globus PKCE login flow
and ALCF-specific constants and readiness helpers.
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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from clio_schemas.secret_storage import CredentialLocationInfo
from clio_schemas.vault import (
    Bearer,
    Credential,
    CredentialExpired,
    CredentialMissing,
    Renewal,
    SignedInOrigin,
    Upkeep,
    VaultError,
)

from clio_agent.vault import get_vault

logger = logging.getLogger("clio_agent.providers.argonne_auth")

_ENV_TOKEN_VARS: tuple[str, ...] = ("CLIO_ARGONNE_TOKEN", "ALCF_INFERENCE_TOKEN")
_GLOBUS_TOKEN_ENDPOINT = "https://auth.globus.org/v2/oauth2/token"

# ---------------------------------------------------------------------------
# Constants — match alcf-agentics-workflow exactly so tokens are shared.
# ---------------------------------------------------------------------------

APP_NAME = "alcf_agentics_workflow"
AUTH_CLIENT_ID = "58fdd3bc-e1c3-4ce5-80ea-8d6b87cfb944"
GATEWAY_CLIENT_ID = "681c10cc-f684-4540-bcd7-0b4df3bc26ef"
GATEWAY_SCOPE = f"https://auth.globus.org/scopes/{GATEWAY_CLIENT_ID}/action_all"
ALCF_SESSION_POLICIES = ["83732ff2-9c42-4548-b5ce-17e498c84f6a"]


def _session_requirements() -> dict[str, Any]:
    """The Globus session requirement every ALCF login asks for."""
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
    """Raised when ``globus-sdk`` is not importable."""


ARGONNE_NOT_INSTALLED_MESSAGE = "ALCF sign-in support is not installed on the connected agent."
ARGONNE_INSTALL_FAILED_MESSAGE = (
    "CLIO could not install ALCF sign-in support. Check the connected agent's "
    "internet connection and try again."
)


class GlobusAuthError(RuntimeError):
    """Auth flow failed (bad domain, network, expired refresh, ...)."""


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
_finished_authentications: dict[str, float] = {}
_pending_authentications_lock = threading.Lock()

FLOW_NOT_FOUND_REASON = "This ALCF sign-in is no longer open. Start sign-in again."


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


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def token_paths() -> tuple[str, ...]:
    """Return legacy Globus SDK token file paths on supported platforms."""
    paths_list = [Path(TOKENS_PATH)]
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            paths_list.append(
                Path(local_app_data) / "globus" / "app" / AUTH_CLIENT_ID / APP_NAME / "tokens.json"
            )
    else:
        xdg_data_home = os.environ.get("XDG_DATA_HOME", "").strip()
        if xdg_data_home:
            paths_list.append(
                Path(xdg_data_home) / "globus" / "app" / AUTH_CLIENT_ID / APP_NAME / "tokens.json"
            )
        paths_list.append(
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
    for path in paths_list:
        resolved = str(path)
        if resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return tuple(out)


def env_token_var(*, respect_policy: bool = True) -> str:
    """Return the ALCF environment variable supplying a bearer token, or ``""``."""
    if os.environ.get("CLIO_VAULT_DIR", "").strip():
        return ""
    if respect_policy and not get_vault().settings.policy.allow_env_credential_seeding:
        return ""
    for var in _ENV_TOKEN_VARS:
        if os.environ.get(var, "").strip():
            return var
    return ""


def _imports_legacy_token_file(vault: Any) -> bool:
    """Whether ``vault`` may import the Globus SDK's ``tokens.json``.

    The file is shared by every CLIO home, but a sign-in made since is stored in the
    default home only: importing it into another home would revive an older, possibly
    expired session there. A site vault is managed for the user and never imports.
    """
    return vault.identity.role == "home" and vault.posture().home_scope == "default"


def import_legacy_token_file(vault: Any | None = None) -> bool:
    """Import an ALCF session from the Globus SDK's ``tokens.json`` into the Vault.

    Sessions signed in through the Globus SDK (an older CLIO, or ALCF's own
    ``inference_auth_token.py``) live in ``tokens.json`` (see :func:`token_paths`).
    Without this, such a user is told to sign in again. Runs only while the default
    home's Vault holds no ALCF credential; the file is left in place for the tools
    that share it. Returns whether a credential was imported.
    """
    import json  # noqa: PLC0415

    from clio_agent.vault.migrate import argonne_credential_from_globus_tokens  # noqa: PLC0415

    vault = vault or get_vault()
    if not _imports_legacy_token_file(vault) or vault.list(provider="argonne"):
        return False
    for path in token_paths():
        try:
            with open(path, encoding="utf-8") as fh:
                loaded = json.load(fh)
        except (OSError, ValueError):
            continue
        data = loaded.get("data") if isinstance(loaded, dict) else None
        by_rs = data.get("DEFAULT") if isinstance(data, dict) else None
        if not isinstance(by_rs, dict):
            continue
        credential = argonne_credential_from_globus_tokens(by_rs)
        if credential is None:
            continue
        try:
            vault.put(credential)
        except (VaultError, RuntimeError, OSError) as exc:
            logger.warning(
                "ALCF token import from %s failed (reason=legacy_token_import_failed): %s",
                path,
                exc,
            )
            return False
        logger.info(
            "ALCF tokens imported from the Globus token file %s (reason=legacy_token_import)",
            path,
        )
        return True
    return False


def tokens_exist() -> bool:
    """Whether ALCF credentials exist in the active Vault (or environment)."""
    vault = get_vault()
    if vault.list(provider="argonne") or import_legacy_token_file(vault):
        return True
    return bool(env_token_var())


def is_signed_in() -> bool:
    """Whether a usable ALCF access token is currently available in the Vault."""
    return check_auth_status()


def get_token_status() -> dict[str, Any]:
    """Return non-secret status metadata for the stored ALCF credential."""
    vault = get_vault()
    entries = vault.list(provider="argonne")
    if entries:
        info = entries[0]
        signed_in = check_auth_status()
        state = "ready" if signed_in else ("rejected" if info.rejected_at else "expired")
        return {
            "signed_in": signed_in,
            "state": state,
            "account": info.account,
            "expires_at": info.expires_at,
            "upkeep": str(info.upkeep),
        }
    env_var = env_token_var()
    if env_var:
        return {
            "signed_in": True,
            "state": "ready",
            "account": f"env:{env_var}",
            "expires_at": None,
            "upkeep": "nothing",
        }
    return {
        "signed_in": False,
        "state": "missing",
        "account": None,
        "expires_at": None,
        "upkeep": None,
    }


def credential_location(*, signed_in: bool = True) -> CredentialLocationInfo:
    """Return non-secret provenance describing where ALCF credentials come from."""
    vault = get_vault()
    posture = vault.posture()
    env_var = env_token_var()
    if env_var and not vault.list(provider="argonne"):
        return CredentialLocationInfo(
            backend="environment",
            store_label=f"Environment ({env_var})",
            scope=env_var,
            locked=False,
            policy_locked=posture.policy_locked,
            swarm=vault.credential_swarm_info("argonne", kind="env_token", signed_in=signed_in),
        )
    return CredentialLocationInfo(
        backend=posture.active_backend,
        store_label=posture.store_label,
        scope="argonne/default",
        locked=posture.locked,
        policy_locked=posture.policy_locked,
        swarm=vault.credential_swarm_info("argonne", kind="globus_oauth", signed_in=signed_in),
    )


def sdk_available() -> bool:
    """Whether the 'argonne' extra (globus-sdk) is importable right now."""
    return importlib.util.find_spec("globus_sdk") is not None


def readiness() -> tuple[str, str, bool]:
    """Return ``(status, status_message, is_authenticated)`` for an ALCF preset."""
    vault = get_vault()
    if os.environ.get("CLIO_VAULT_DIR", "").strip():
        try:
            cred = vault.get("argonne", min_life=timedelta(minutes=5))
            if isinstance(cred.secret, Bearer) and cred.secret.token.strip():
                return "ready", "ALCF credential active in site vault", True
        except CredentialExpired as exc:
            return "auth_required", str(exc), False
        except VaultError as exc:
            return "auth_required", str(exc), False
        return "auth_required", "ALCF site vault returned no access token", False

    if env_token_var():
        return "ready", "ALCF token present in environment", True
    if not tokens_exist():
        if not sdk_available():
            from clio_agent.providers.support_restore import (  # noqa: PLC0415
                missing_support_status,
            )

            return (*missing_support_status("argonne"), False)
        return "auth_required", "no Globus token stored; authenticate ALCF before connecting", False
    if check_auth_status():
        return "ready", "Globus token validated", True
    return (
        "auth_required",
        "stored Globus token could not be refreshed; authenticate ALCF",
        False,
    )


def sign_out() -> None:
    """Revoke and delete every stored ALCF Globus token from the Vault."""
    vault = get_vault()
    for info in list(vault.list(provider="argonne")):
        try:
            vault.sign_out(info.id)
        except Exception as exc:  # noqa: BLE001 - best-effort revoke, deletion proceeds
            logger.warning("ALCF sign_out failed for %s: %s", info.id, exc)
            vault.store.delete_entry_raw(info.id)
    for path in token_paths():
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


logout = sign_out


def get_access_token(force_refresh: bool = False, *, allow_interactive: bool = True) -> str:
    """Return a valid bearer token for the ALCF inference gateway from the Vault.

    Raises:
        GlobusAuthError: No valid credential exists or renewal failed.
    """
    vault = get_vault()
    import_legacy_token_file(vault)
    min_life = timedelta(days=3650) if force_refresh else timedelta(minutes=5)
    try:
        cred = vault.get("argonne", min_life=min_life)
    except (CredentialMissing, CredentialExpired, VaultError) as exc:
        if not allow_interactive:
            raise GlobusAuthError(
                f"argonne login required (reason=argonne_login_required): {exc}"
            ) from exc
        raise GlobusAuthError(f"Failed to obtain ALCF access token: {exc}") from exc
    if not isinstance(cred.secret, Bearer) or not cred.secret.token.strip():
        raise GlobusAuthError("Vault returned an empty ALCF access token.")
    return cred.secret.token.strip()


def check_auth_status() -> bool:
    """True when the Vault can supply a valid ALCF token without interactive login."""
    try:
        return bool(get_access_token(force_refresh=False, allow_interactive=False))
    except Exception as exc:  # noqa: BLE001 - auth probe failures are non-fatal
        logger.info("ALCF auth probe failed: %s", exc)
        return False


def begin_authentication(*, force_login: bool = False) -> PendingAuthentication:
    """Start a remote-safe Globus PKCE login and return its browser URL."""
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
    """``(state, reason)`` of one :func:`begin_authentication` flow."""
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


def _store_token_response_in_vault(response: Any) -> None:
    by_rs = dict(getattr(response, "by_resource_server", None) or {})
    gw = by_rs.get(GATEWAY_CLIENT_ID)
    if not isinstance(gw, dict):
        # Fall back to first resource server entry that carries an access token.
        for candidate in by_rs.values():
            if isinstance(candidate, dict) and candidate.get("access_token"):
                gw = candidate
                break
    if not isinstance(gw, dict) or not str(gw.get("access_token") or "").strip():
        raise GlobusAuthError("Globus token response did not include an ALCF access token.")

    access_token = str(gw["access_token"]).strip()
    refresh_token = str(gw.get("refresh_token") or "").strip()
    expires_at: datetime | None = None
    raw_exp = gw.get("expires_at_seconds")
    if isinstance(raw_exp, (int, float)):
        expires_at = datetime.fromtimestamp(float(raw_exp), tz=UTC)
    scopes = [s for s in str(gw.get("scope") or "").split() if s]

    renewal: Renewal | None = None
    if refresh_token:
        renewal = Renewal(
            refresh_token=refresh_token,
            token_endpoint=_GLOBUS_TOKEN_ENDPOINT,
            client_id=AUTH_CLIENT_ID,
            single_use=False,
            renewer="globus_oauth",
            scopes=scopes,
        )

    extra: dict[str, Any] = {}
    id_token = getattr(response, "data", None)
    if isinstance(id_token, dict) and isinstance(id_token.get("id_token"), str):
        extra["id_token"] = id_token["id_token"]

    cred = Credential(
        id="argonne/default",
        provider="argonne",
        kind="globus_pkce",
        account="default",
        resource=GATEWAY_CLIENT_ID,
        secret=Bearer(token=access_token, extra=extra),
        renewal=renewal,
        upkeep=Upkeep.ITSELF if renewal is not None else Upkeep.NOTHING,
        expires_at=expires_at,
        origin=SignedInOrigin(),
        updated_at=datetime.now(UTC),
        scopes=scopes,
        metadata={"resource_server": GATEWAY_CLIENT_ID, "app_name": APP_NAME},
    )
    get_vault().put(cred)


def complete_authentication(flow_id: str, authorization_code: str) -> None:
    """Exchange a browser authorization code and persist credentials in the Vault."""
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
        _store_token_response_in_vault(response)
    except Exception as exc:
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
    by_server = getattr(response, "by_resource_server", None) or {}
    logger.info(
        "alcf sign-in: reason=argonne_auth_flow_completed flow=%s resource_servers=%s scopes=%s",
        normalized_flow_id[:6],
        sorted(by_server),
        sorted(str(data.get("scope", "")) for data in by_server.values()),
    )


def authenticate(force: bool = False) -> None:
    """Validate or refresh ALCF credentials stored in the Vault."""
    get_access_token(force_refresh=force)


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
        pending = begin_authentication(force_login=args.force)
        print(f"Open in browser:\n{pending.authorization_url}\n")
        code = input("Paste Globus authorization code: ").strip()
        complete_authentication(pending.flow_id, code)
        print("ALCF access token stored in vault.")
    elif args.action == "get-access-token":
        if not tokens_exist():
            raise SystemExit("No tokens in vault; run 'authenticate' first.")
        print(get_access_token(force_refresh=args.force))
    elif args.action == "status":
        ok = check_auth_status()
        print("ok" if ok else "login required")
        raise SystemExit(0 if ok else 1)


if __name__ == "__main__":  # pragma: no cover
    _main()
