"""GitHub Copilot sign-in via a remote grant, linked GitHub account or local CLI.

The GACT server registers one token source at startup (the connected-storage
vault's GitHub account, see ``gact/routes/provider_auth_copilot.py``). The
provider reads it for the client's ``github_token`` and answers the runtime's
per-session ``github_token_provider`` callback from it, so a refreshed GitHub
token reaches a long-lived session without a restart. Without a linked account,
CLIO checks the policy-approved GitHub CLI and then the host's ``copilot login``.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from clio_schemas.secret_storage import CredentialLocationInfo

from clio_agent.providers.copilot.errors import (
    COPILOT_SIGNED_OUT_MESSAGE,
    CopilotAuthRequiredError,
)

#: Returns ``(access_token, seconds_of_remaining_life)``; raises ``PermissionError``
#: when the GitHub account is signed out or its refresh was refused.
TokenSource = Callable[[], tuple[str, int]]

#: The runtime's ``session.create`` refuses a token with this many seconds left or fewer.
RUNTIME_MIN_TOKEN_LIFETIME_S = 3600
#: A token source refreshes a grant once its remaining life falls below this: the
#: runtime's floor plus a margin, so a session never receives a token at the floor.
TOKEN_REFRESH_LEAD_S = RUNTIME_MIN_TOKEN_LIFETIME_S + 900
TOKEN_LIFETIME_S = 2 * RUNTIME_MIN_TOKEN_LIFETIME_S

_LOCK = threading.Lock()
_SOURCE: TokenSource | None = None
_CLI_FINGERPRINT: bytes | None = None
_GH_CACHE_TTL_S = 30.0
_GH_CACHE_TOKEN = ""
_GH_CACHE_AT = 0.0
_GH_CACHE_ENV_ALLOWED: bool | None = None
_GH_DEFAULT_LIFETIME_S = 86400
_GH_ENV_VARS: tuple[str, ...] = ("GH_TOKEN", "GITHUB_TOKEN")
GITHUB_CLI_STORE_LABEL = "GitHub CLI"


def gh_cli_location(*, policy_locked: bool = False, detail: str = "") -> CredentialLocationInfo:
    """Return non-secret provenance for a credential supplied by ``gh auth token``."""
    from clio_schemas.secret_storage import CredentialLocationInfo  # noqa: PLC0415

    return CredentialLocationInfo(
        backend="external_cli",
        store_label=GITHUB_CLI_STORE_LABEL,
        scope="gh auth token",
        locked=False,
        policy_locked=policy_locked,
        detail=detail,
    )


def gh_env_token_var(*, respect_policy: bool = True) -> str:
    """Return ``GH_TOKEN`` or ``GITHUB_TOKEN`` when set in the environment, else ``""``."""
    from clio_agent.secrets import env_credentials_allowed  # noqa: PLC0415

    if respect_policy and not env_credentials_allowed():
        return ""
    for env_key in _GH_ENV_VARS:
        if os.environ.get(env_key, "").strip():
            return env_key
    return ""


def gh_cli_token(*, force_refresh: bool = False) -> str:
    """Return a GitHub token from ``GH_TOKEN``/``GITHUB_TOKEN`` or ``gh auth token``.

    Cached briefly in-process so readiness polls do not spawn ``gh`` on every read.
    Returns ``""`` when ``gh`` is absent, signed out, or times out. Honours
    ``secrets.allow_env_credential_seeding`` so environment tokens are never
    accepted (directly or via ``gh``) when blocked by policy.
    """
    global _GH_CACHE_TOKEN, _GH_CACHE_AT, _GH_CACHE_ENV_ALLOWED
    from clio_agent.secrets import env_credentials_allowed  # noqa: PLC0415

    env_allowed = env_credentials_allowed()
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
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "text": True,
            "timeout": 3.0,
        }
        if not env_allowed:
            kwargs["env"] = {k: v for k, v in os.environ.items() if k not in _GH_ENV_VARS}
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


def account_changed() -> None:
    """Retire sessions and model verification belonging to the previous login."""
    from clio_agent.providers.copilot import host_login  # noqa: PLC0415
    from clio_agent.providers.copilot.sessions import SESSION_POOL  # noqa: PLC0415
    from clio_agent.providers.model_discovery.overlay import update_entry_fields  # noqa: PLC0415

    host_login.clear_cache()
    SESSION_POOL.release_all()
    update_entry_fields("copilot", {"account_changed_at": datetime.now(timezone.utc).isoformat()})


def cli_login() -> tuple[Literal["gh", "host"], str]:
    """Select the first usable local login and invalidate stale Copilot sessions."""
    global _CLI_FINGERPRINT

    token = gh_cli_token()
    source: Literal["gh", "host"] = "gh" if token else "host"
    if not token:
        from clio_agent.providers.copilot import host_login  # noqa: PLC0415

        try:
            token = host_login.host_token()
        except host_login.HostLoginError as exc:
            raise CopilotAuthRequiredError(COPILOT_SIGNED_OUT_MESSAGE, detail=exc.reason) from exc
    fingerprint = hashlib.sha256(token.encode()).digest()
    with _LOCK:
        changed = _CLI_FINGERPRINT is not None and _CLI_FINGERPRINT != fingerprint
        _CLI_FINGERPRINT = fingerprint
    if changed:
        account_changed()
    return source, token


def cli_credential() -> tuple[str, int]:
    """Resolve local CLI sign-ins only when no grant or linked account owns the request."""
    source, token = cli_login()
    return token, _GH_DEFAULT_LIFETIME_S if source == "gh" else TOKEN_LIFETIME_S


_REMOTE_COPILOT_REVOCATION_WIRED: set[int] = set()


def remote_grant_copilot_credential() -> tuple[str, int]:
    """Acquire ``(token, expires_in)`` from an active remote grant for Copilot/GitHub.

    Subscribes ``SESSION_POOL.release_all()`` to the remote grant's revocation
    hook and propagates :class:`GrantError` directly so the shared turn-failure
    boundary reports grant revocation rather than a false sign-out.
    """
    from clio_agent.grants.errors import GrantError  # noqa: PLC0415
    from clio_agent.grants.remote_broker import (  # noqa: PLC0415
        get_active_remote_grant_session,
    )
    from clio_agent.grants.token import parse_utc_iso  # noqa: PLC0415

    remote = get_active_remote_grant_session()
    if remote is None:
        raise CopilotAuthRequiredError(
            COPILOT_SIGNED_OUT_MESSAGE, detail="remote_grant_unavailable"
        )
    pid = "copilot" if remote.covers_provider("copilot") else "github"
    if not remote.covers_provider(pid):
        raise GrantError(
            "provider_disallowed",
            f"Provider '{pid}' is not covered by the active grant.",
            detail={
                "grant_id": remote.grant.grant_id,
                "provider_id": pid,
                "target_site": remote.grant.target_site,
            },
        )
    rid = id(remote)
    if rid not in _REMOTE_COPILOT_REVOCATION_WIRED:
        _REMOTE_COPILOT_REVOCATION_WIRED.add(rid)

        def _teardown(_push: Any) -> None:
            from clio_agent.providers.copilot.sessions import SESSION_POOL  # noqa: PLC0415

            SESSION_POOL.release_all()

        remote.on_revoked(_teardown)
    try:
        resp = remote.acquire_provider_credential(pid)
    except GrantError:
        from clio_agent.providers.copilot.sessions import SESSION_POOL  # noqa: PLC0415

        SESSION_POOL.release_all()
        raise
    token = (resp.credential or "").strip()
    if not token:
        raise GrantError(
            "provider_credential_unavailable",
            "Remote grant returned an empty Copilot token.",
            detail={
                "grant_id": remote.grant.grant_id,
                "provider_id": pid,
                "target_site": remote.grant.target_site,
            },
        )
    rem = _GH_DEFAULT_LIFETIME_S
    if resp.expires_at:
        try:
            rem = int(parse_utc_iso(resp.expires_at) - time.time())
        except ValueError:
            rem = _GH_DEFAULT_LIFETIME_S
    if rem <= 0:
        raise GrantError(
            "grant_expired",
            "Remote Copilot credential lease has expired.",
            detail={
                "grant_id": remote.grant.grant_id,
                "provider_id": pid,
                "target_site": remote.grant.target_site,
            },
        )
    # CLIO enforces exact grant TTL and revocation on every query and via
    # ``remote.on_revoked``; keep ``expiresIn`` above the Copilot SDK runtime's
    # minimum-lifetime floor so a valid 1-hour grant is not rejected at connect.
    return token, max(rem, RUNTIME_MIN_TOKEN_LIFETIME_S + 60)


def github_credential() -> tuple[str, int]:
    """The signed-in GitHub token and its remaining lifetime in seconds."""
    from clio_agent.grants.remote_broker import (  # noqa: PLC0415
        get_active_remote_grant_session,
    )

    remote = get_active_remote_grant_session()
    if remote is not None and (
        remote.covers_provider("copilot") or remote.covers_provider("github")
    ):
        return remote_grant_copilot_credential()
    with _LOCK:
        source = _SOURCE
    if source is None:
        return cli_credential()
    try:
        token, expires_in = source()
    except PermissionError as exc:
        # The GitHub link's typed reason (github_link.py), with its plain words.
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
    from clio_agent.grants.errors import GrantError  # noqa: PLC0415

    try:
        github_credential()
    except (CopilotAuthRequiredError, GrantError):
        return False
    return True


async def token_provider(args: Any) -> dict[str, Any]:
    """The runtime's per-session ``github_token_provider`` callback.

    A signed-out account answers ``cancelled``: the runtime then rejects the
    session instead of falling back to any ambient login. The lifetime is the
    grant's real one; a token that could not be refreshed past
    :data:`RUNTIME_MIN_TOKEN_LIFETIME_S` is still handed over, so the runtime's
    own refusal is what the turn reports.
    """
    from clio_agent.grants.errors import GrantError  # noqa: PLC0415

    try:
        token, expires_in = await asyncio.to_thread(github_credential)
    except (CopilotAuthRequiredError, GrantError):
        return {"kind": "cancelled"}
    return {"kind": "token", "accessToken": token, "expiresIn": expires_in}


__all__ = [
    "RUNTIME_MIN_TOKEN_LIFETIME_S",
    "TOKEN_REFRESH_LEAD_S",
    "TokenSource",
    "gh_cli_token",
    "github_credential",
    "github_token",
    "remote_grant_copilot_credential",
    "set_token_source",
    "signed_in",
    "token_provider",
]
