"""GitHub Copilot sign-in: CLIO's own GitHub account, never the runtime's stored login.

The GACT server registers one token source at startup (the connected-storage
vault's GitHub account, see ``gact/routes/provider_auth_copilot.py``). The
provider reads it for the client's ``github_token`` and answers the runtime's
per-session ``github_token_provider`` callback from it, so a refreshed GitHub
token reaches a long-lived session without a restart. With no source, or a
signed-out account, every read raises :class:`CopilotAuthRequiredError`.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from clio_schemas.vault import (
    Bearer,
    Credential,
    CredentialExpired,
    CredentialMissing,
    VaultError,
)

if TYPE_CHECKING:
    from clio_schemas.secret_storage import CredentialLocationInfo

from clio_agent.providers.copilot.errors import (
    COPILOT_SIGNED_OUT_MESSAGE,
    CopilotAuthRequiredError,
)
from clio_agent.vault import get_vault

#: Returns ``(access_token, seconds_of_remaining_life)``; raises ``PermissionError``
#: when the GitHub account is signed out or its refresh was refused.
TokenSource = Callable[[], tuple[str, int]]

#: The runtime's ``session.create`` refuses a token with this many seconds left or fewer.
RUNTIME_MIN_TOKEN_LIFETIME_S = 3600
#: A token source refreshes a grant once its remaining life falls below this: the
#: runtime's floor plus a margin, so a session never receives a token at the floor.
TOKEN_REFRESH_LEAD_S = RUNTIME_MIN_TOKEN_LIFETIME_S + 900

_LOCK = threading.Lock()
_SOURCE: TokenSource | None = None
_GH_CACHE_TTL_S = 30.0
_GH_CACHE_TOKEN = ""
_GH_CACHE_AT = 0.0
_GH_CACHE_ENV_ALLOWED: bool | None = None
_GH_DEFAULT_LIFETIME_S = 86400
_GH_ENV_VARS: tuple[str, ...] = ("GH_TOKEN", "GITHUB_TOKEN")
GITHUB_CLI_STORE_LABEL = "GitHub CLI"


def _is_site_vault() -> bool:
    return bool(os.environ.get("CLIO_VAULT_DIR", "").strip())


def _env_credentials_allowed() -> bool:
    if _is_site_vault():
        return False
    return bool(get_vault().settings.policy.allow_env_credential_seeding)


def gh_cli_location(
    *, policy_locked: bool = False, detail: str = "", signed_in: bool = True
) -> CredentialLocationInfo:
    """Return non-secret provenance for a credential supplied by ``gh auth token``."""
    from clio_schemas.secret_storage import CredentialLocationInfo  # noqa: PLC0415

    swarm = get_vault().credential_swarm_info("copilot", kind="gh_cli", signed_in=signed_in)
    return CredentialLocationInfo(
        backend="external_cli",
        store_label=GITHUB_CLI_STORE_LABEL,
        scope="gh auth token",
        locked=False,
        policy_locked=policy_locked,
        detail=detail,
        swarm=swarm,
    )


def gh_env_token_var(*, respect_policy: bool = True) -> str:
    """Return ``GH_TOKEN`` or ``GITHUB_TOKEN`` when set in the environment, else ``""``."""
    if respect_policy and not _env_credentials_allowed():
        return ""
    for env_key in _GH_ENV_VARS:
        if os.environ.get(env_key, "").strip():
            return env_key
    return ""


def gh_cli_token(*, force_refresh: bool = False) -> str:
    """Return a GitHub token from ``GH_TOKEN``/``GITHUB_TOKEN`` or ``gh auth token``.

    Cached briefly in-process so readiness polls do not spawn ``gh`` on every read.
    Returns ``""`` when ``gh`` is absent, signed out, or times out.
    """
    global _GH_CACHE_TOKEN, _GH_CACHE_AT, _GH_CACHE_ENV_ALLOWED
    if _is_site_vault():
        return ""
    env_allowed = _env_credentials_allowed()
    if env_allowed:
        for env_key in _GH_ENV_VARS:
            env_tok = os.environ.get(env_key, "").strip()
            if env_tok:
                return env_tok
    now = time.monotonic()
    with _LOCK:
        if (
            not force_refresh
            and _GH_CACHE_AT > 0.0
            and _GH_CACHE_ENV_ALLOWED is env_allowed
            and (now - _GH_CACHE_AT) < _GH_CACHE_TTL_S
        ):
            return _GH_CACHE_TOKEN
    gh = shutil.which("gh")
    token = ""
    if gh:
        from clio_agent.runtime.github_cli import without_bus_launch  # noqa: PLC0415

        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "text": True,
            "timeout": 3.0,
            "env": without_bus_launch(
                os.environ
                if env_allowed
                else {k: v for k, v in os.environ.items() if k not in _GH_ENV_VARS}
            ),
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run([gh, "auth", "token"], check=False, **kwargs)
            if proc.returncode == 0:
                token = (proc.stdout or "").strip()
        except (OSError, subprocess.SubprocessError):
            token = ""
    with _LOCK:
        _GH_CACHE_TOKEN = token
        _GH_CACHE_AT = time.monotonic()
        _GH_CACHE_ENV_ALLOWED = env_allowed
    return token


def set_token_source(source: TokenSource | None) -> None:
    """Install (or clear) the GitHub credential source for this process."""
    global _SOURCE
    with _LOCK:
        _SOURCE = source


def has_token_source() -> bool:
    """Return True when a CLIO-owned token source is registered for this process."""
    with _LOCK:
        return _SOURCE is not None


def get_vault_copilot_credential() -> Credential | None:
    """Return the active Copilot or GitHub :class:`Credential` from the Vault, if any."""
    vault = get_vault()
    lead = timedelta(seconds=TOKEN_REFRESH_LEAD_S)
    for provider in ("copilot", "github"):
        try:
            cred = vault.get(provider, min_life=lead)
            if isinstance(cred.secret, Bearer) and cred.secret.token.strip():
                return cred
        except CredentialMissing:
            continue
        except CredentialExpired:
            from clio_agent.providers.copilot.sessions import SESSION_POOL  # noqa: PLC0415

            SESSION_POOL.release_all()
            raise
    return None


def github_credential() -> tuple[str, int]:
    """The signed-in GitHub token and its remaining lifetime in seconds."""
    site_vault = _is_site_vault()
    try:
        cred = get_vault_copilot_credential()
    except CredentialExpired as exc:
        raise CopilotAuthRequiredError(
            COPILOT_SIGNED_OUT_MESSAGE, detail=f"credential_expired: {exc}"
        ) from exc
    except VaultError as exc:
        if site_vault:
            raise CopilotAuthRequiredError(COPILOT_SIGNED_OUT_MESSAGE, detail=str(exc)) from exc
        cred = None

    if cred is not None and isinstance(cred.secret, Bearer):
        token = cred.secret.token.strip()
        if token:
            rem = _GH_DEFAULT_LIFETIME_S
            if cred.expires_at is not None:
                rem = int((cred.expires_at - datetime.now(UTC)).total_seconds())
                if rem <= 0:
                    raise CopilotAuthRequiredError(
                        COPILOT_SIGNED_OUT_MESSAGE, detail="github_token_expired"
                    )
                if site_vault:
                    rem = max(rem, RUNTIME_MIN_TOKEN_LIFETIME_S + 60)
            return token, max(1, rem)

    if site_vault:
        from clio_agent.providers.copilot.sessions import SESSION_POOL  # noqa: PLC0415

        SESSION_POOL.release_all()
        raise CopilotAuthRequiredError(
            COPILOT_SIGNED_OUT_MESSAGE, detail="site_vault_credential_missing"
        )

    with _LOCK:
        source = _SOURCE
    if source is None:
        cli_tok = gh_cli_token()
        if cli_tok:
            return cli_tok, _GH_DEFAULT_LIFETIME_S
        raise CopilotAuthRequiredError(
            COPILOT_SIGNED_OUT_MESSAGE, detail="github_sign_in_unavailable"
        )
    try:
        token, expires_in = source()
    except PermissionError as exc:
        reason = getattr(exc, "reason", "")
        detail = f"{reason}: {exc}" if reason else str(exc)
        raise CopilotAuthRequiredError(COPILOT_SIGNED_OUT_MESSAGE, detail=detail) from exc
    if not token:
        raise CopilotAuthRequiredError(COPILOT_SIGNED_OUT_MESSAGE, detail="github_token_empty")
    return token, max(1, int(expires_in))


def github_token() -> str:
    """The signed-in GitHub token (see :func:`github_credential`)."""
    return github_credential()[0]


def signed_in() -> bool:
    """Whether a GitHub token can be read right now (refreshing it when due)."""
    try:
        github_credential()
    except (CopilotAuthRequiredError, VaultError):
        return False
    return True


async def token_provider(args: Any) -> dict[str, Any]:
    """The runtime's per-session ``github_token_provider`` callback."""
    try:
        token, expires_in = await asyncio.to_thread(github_credential)
    except (CopilotAuthRequiredError, VaultError):
        return {"kind": "cancelled"}
    return {"kind": "token", "accessToken": token, "expiresIn": expires_in}


__all__ = [
    "RUNTIME_MIN_TOKEN_LIFETIME_S",
    "TOKEN_REFRESH_LEAD_S",
    "TokenSource",
    "get_vault_copilot_credential",
    "gh_cli_location",
    "gh_cli_token",
    "gh_env_token_var",
    "github_credential",
    "github_token",
    "set_token_source",
    "signed_in",
    "token_provider",
]
