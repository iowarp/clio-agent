"""GitHub Copilot adapter for the generic ``POST /v1/providers/{id}/auth`` interface.

The Copilot row can reuse the host's ``copilot login`` or start the same
GitHub App device flow Settings > Sources uses
(:mod:`clio_agent.gact.storage.github_oauth`) and writes the same account-vault
entry, so one GitHub sign-in in CLIO covers sources, the agent's ``gh`` and Copilot: all
three read it through :mod:`clio_agent.gact.storage.github_link`.

``start`` returns the device code, or, when CLIO is already signed in to
GitHub, a flow that is complete as soon as it is polled (the account is reused,
not asked for again). ``status``/``complete`` poll GitHub for the code's
approval. There is no Copilot logout: signing out of GitHub happens once, in
Settings > Sources, and that drops the Copilot sessions too
(:func:`install_copilot_token_source`). A host login is read-only.
"""

from __future__ import annotations

import asyncio
import importlib.util
import secrets
from typing import Any, Literal

from fastapi import HTTPException

from clio_agent.gact.provider_catalog_snapshot import invalidate_provider
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo, LMProviderPreset
from clio_agent.providers.copilot import host_login
from clio_agent.providers.dependencies import (
    ProviderDependencyInstallError,
    ensure_copilot_support,
)

__all__ = [
    "copilot_complete",
    "copilot_handshake_gate",
    "copilot_readiness",
    "copilot_start",
    "copilot_status",
    "install_copilot_token_source",
]

#: Flow ids for a start that reused the already signed-in GitHub account.
READY_FLOW_PREFIX = "github-account-ready:"
HOST_FLOW_PREFIX = "copilot-host-login:"
_GITHUB = "github"
_VAULT_LOCKED = (
    "The encrypted credential vault is locked. "
    "Unlock it in Security settings to use GitHub Copilot."
)


def _error(status_code: int, *, error: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=error, message=message, recoverable=True)
        ).model_dump(exclude_none=True),
    )


def _storage(app: Any) -> Any:
    from clio_agent.gact.lazy_routes import ensure_group_mounted  # noqa: PLC0415

    ensure_group_mounted(app, "connected_storage")
    service = getattr(app.state, "connected_storage", None)
    if service is None:
        raise _error(
            503,
            error="github_sign_in_unavailable",
            message="GitHub sign-in is not available on this CLIO.",
        )
    return service


def _account(service: Any) -> Any:
    return service.auth.account_login(service.principal, service.store.clio_id, _GITHUB)


def install_copilot_token_source(service: Any) -> None:
    """Point the Copilot provider at this CLIO's GitHub account (once, at startup).

    The token is read on every use through the vault's own refresh path, so a
    sign-in, refresh or sign-out takes effect without a restart. An expiring grant
    is refreshed ahead of the runtime's minimum token lifetime
    (:data:`~clio_agent.providers.copilot.auth.TOKEN_REFRESH_LEAD_S`). Dropping the
    GitHub clients (sign-out, a rejected token, a new grant) releases the
    Copilot sessions and marks its model list unverified.
    """
    from clio_agent.gact.storage.github_link import COPILOT, GitHubLink  # noqa: PLC0415
    from clio_agent.providers.copilot import auth  # noqa: PLC0415

    link = GitHubLink.of(service)

    def token() -> tuple[str, int]:
        from clio_agent.secrets import SecretVaultLockedError, get_secret_store  # noqa: PLC0415

        secret_store = get_secret_store()
        if secret_store.posture().locked and secret_store.list_metadata("storage-oauth/github/"):
            raise SecretVaultLockedError(_VAULT_LOCKED)
        if not service.auth.account_connected(service.principal, service.store.clio_id, _GITHUB):
            return auth.cli_credential()
        # The one GitHub link; an unusable one raises its typed reason (a PermissionError).
        return link.credential(COPILOT, refresh_within=auth.TOKEN_REFRESH_LEAD_S)

    auth.set_token_source(token)
    service.github.on_client_dropped(auth.account_changed)


def _refresh_copilot(app: Any, service: Any, presets: list[LMProviderPreset]) -> None:
    """A new GitHub grant: drop clients holding the old one, re-check the Copilot rows."""
    service.github.clear()
    for preset in (p for p in presets if p.provider == "copilot"):
        invalidate_provider(app, preset.id)


def _remote_connected() -> bool | None:
    """A covered grant owns the decision even after it has been revoked."""
    from clio_agent.grants.remote_broker import get_active_remote_grant_session  # noqa: PLC0415

    remote = get_active_remote_grant_session()
    if remote is not None and (
        remote.covers_provider("copilot") or remote.covers_provider(_GITHUB)
    ):
        return bool(remote.connected and not remote.revoked)
    return None


def copilot_vault_connected(app: Any) -> bool:
    """Return True when CLIO's vault holds a usable GitHub account grant.

    Works both before and after ``app.state.connected_storage`` lazily mounts,
    and returns ``False`` when the secret store is locked or policy-blocked.
    """
    from clio_agent.secrets import get_secret_store  # noqa: PLC0415

    remote = _remote_connected()
    if remote is not None:
        return remote
    service = getattr(app.state, "connected_storage", None)
    if service is not None:
        return bool(
            service.auth.account_connected(service.principal, service.store.clio_id, _GITHUB)
        )
    store = get_secret_store()
    posture = store.posture()
    if posture.locked or posture.active_backend == "policy_blocked":
        return False
    gh_meta = store.list_metadata("storage-oauth/github/")
    return any(not meta.extra.get("invalid") for meta in gh_meta.values())


def _account_source(app: Any) -> tuple[Literal["remote", "vault", "gh", "host", ""], str]:
    """Check local sign-in state without refreshing a grant or contacting GitHub."""
    from clio_agent.providers.copilot import auth  # noqa: PLC0415
    from clio_agent.providers.copilot.errors import CopilotAuthRequiredError  # noqa: PLC0415
    from clio_agent.secrets import get_secret_store  # noqa: PLC0415

    remote = _remote_connected()
    if remote is not None:
        return ("remote", "") if remote else ("", "The remote GitHub grant is not active.")
    store = get_secret_store()
    if store.posture().locked and store.list_metadata("storage-oauth/github/"):
        return "", _VAULT_LOCKED
    if copilot_vault_connected(app):
        return "vault", ""
    try:
        return auth.cli_login()[0], ""
    except CopilotAuthRequiredError as exc:
        return "", str(exc)


def copilot_readiness(app: Any, *, ignore_startup: bool = False) -> tuple[str, str, bool, str]:
    """``(status, message, verified, default_model)`` for the Copilot row.

    Ready only when CLIO is signed in to GitHub AND a ``list_models()`` read under
    that sign-in has succeeded and is still fresh: a signed-in account without a
    seat (or with the CLI policy off) never shows as ready. Reads only local
    state, never the network.
    """
    from clio_agent.providers import model_discovery  # noqa: PLC0415
    from clio_agent.providers.support_restore import missing_support_status  # noqa: PLC0415

    if importlib.util.find_spec("copilot") is None:
        return (*missing_support_status("copilot"), False, "")
    source, refusal = _account_source(app)
    if not source:
        return "auth_required", refusal, False, ""
    try:
        overlay = model_discovery.overlay_models_wire("copilot", "copilot")
    except model_discovery.OverlayMalformedError as exc:
        return "unavailable", f"GitHub Copilot model catalog is invalid: {exc}", False, ""
    if overlay and overlay.get("models") and not overlay.get("staleness"):
        return (
            "ready",
            "GitHub Copilot models verified for the signed-in GitHub account",
            True,
            str(overlay.get("default_model") or ""),
        )
    startup_check = getattr(app.state, "provider_catalog_startup_task", None)
    if not ignore_startup and startup_check is not None and not startup_check.done():
        return "auth_check_required", "GitHub Copilot models are being checked", False, ""
    return (
        "auth_check_required",
        "Signed in to GitHub. Check the provider to verify Copilot access.",
        False,
        "",
    )


def _unverified_handshake(error: str, *, connectivity: str, auth: str, at: str) -> dict[str, Any]:
    return {
        "models": [],
        "source": "unavailable",
        "error": error,
        "connectivity": connectivity,
        "auth": auth,
        "latency_ms": None,
        "generated_at": at,
    }


async def copilot_handshake_gate(
    app: Any, preset: LMProviderPreset, *, refresh: bool
) -> dict[str, Any] | None:
    """The Copilot handshake answer when it is not verified, else ``None``.

    ``refresh`` re-reads ``list_models()`` under the current GitHub sign-in. A
    refused sign-in reports ``auth: rejected``; missing support names the install;
    any other failure keeps the runtime's own words.
    """
    from datetime import datetime, timezone  # noqa: PLC0415

    from clio_agent.providers import model_discovery  # noqa: PLC0415
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415
    from clio_agent.providers.copilot.errors import (  # noqa: PLC0415
        COPILOT_INSTALL_FAILED_MESSAGE,
        COPILOT_SIGNED_OUT_MESSAGE,
        contains_copilot_auth_required,
        contains_copilot_dependency_error,
    )

    status, message, verified, _ = copilot_readiness(app)
    if refresh and status not in {"auth_required", "install_required", "support_restoring"}:
        provider = get_provider(preset.id)
        results = await model_discovery.refresh_all(presets=[provider]) if provider else []
        result = results[0] if results else {}
        failure = str(result.get("failed_reason") or "")
        if failure:
            refused = contains_copilot_auth_required(failure)
            missing = contains_copilot_dependency_error(failure)
            return _unverified_handshake(
                COPILOT_SIGNED_OUT_MESSAGE
                if refused
                else COPILOT_INSTALL_FAILED_MESSAGE
                if missing
                else failure,
                connectivity="ok" if refused else "unreachable",
                auth="rejected" if refused else "deferred",
                at=str(result.get("generated_at") or ""),
            )
        status, message, verified, _ = copilot_readiness(app, ignore_startup=True)
    if verified:
        return None
    return _unverified_handshake(
        message,
        connectivity="unreachable" if status == "install_required" else "skipped",
        auth="missing" if status in {"auth_required", "install_required"} else "deferred",
        at=datetime.now(timezone.utc).isoformat(),
    )


async def copilot_start(
    preset: LMProviderPreset, body: dict[str, Any], app: Any, presets: list[LMProviderPreset]
) -> dict[str, Any]:
    """Start (or reuse) CLIO's GitHub sign-in for the Copilot row."""
    del preset, presets
    from clio_agent.gact.storage.auth import application  # noqa: PLC0415
    from clio_agent.secrets import SecretVaultLockedError, get_secret_store  # noqa: PLC0415

    if get_secret_store().posture().locked:
        raise SecretVaultLockedError("Encrypted secret vault is locked.")
    try:
        installed = await asyncio.to_thread(ensure_copilot_support)
    except ProviderDependencyInstallError as exc:
        raise _error(
            503,
            error="dependency_install_failed",
            message=f"CLIO could not install GitHub Copilot support on the connected agent: {exc}",
        ) from exc
    prefix = "Installed GitHub Copilot support on this agent. " if installed else ""
    if not body.get("force") and (await asyncio.to_thread(_account_source, app))[0] == "host":
        login = await asyncio.to_thread(host_login.host_user)
        return {
            "flow_id": HOST_FLOW_PREFIX + secrets.token_urlsafe(12),
            "instructions": prefix
            + f"Using this machine's `copilot login`{f' ({login})' if login else ''}. Checking Copilot.",
        }
    service = await asyncio.to_thread(_storage, app)
    record = _account(service)
    if not body.get("force") and await asyncio.to_thread(service.auth.connected, record):
        name = service.auth.account_name(service.principal, service.store.clio_id, _GITHUB)
        return {
            "flow_id": READY_FLOW_PREFIX + secrets.token_urlsafe(12),
            "instructions": prefix
            + f"Using CLIO's GitHub sign-in{f' ({name})' if name else ''}. Checking Copilot.",
        }
    try:
        started = await asyncio.to_thread(service.auth.start, record, application(_GITHUB))
    except (ValueError, PermissionError) as exc:
        raise _error(502, error="github_auth_failed", message=str(exc)) from exc
    return {
        "flow_id": started["flow_id"],
        "device": {
            "user_code": started["user_code"],
            "verification_url": started["authorization_url"],
            "interval": int(started["interval"]),
        },
        "instructions": prefix
        + "Enter the code on GitHub. This one GitHub sign-in covers GitHub sources, Copilot "
        "and the agent's GitHub CLI (gh).",
    }


async def _account_state(app: Any) -> dict[str, Any]:
    """Whether CLIO is signed in to GitHub, read from local state (``signed_in``/``signed_out``)."""
    source, refusal = await asyncio.to_thread(_account_source, app)
    return {
        "state": "signed_in" if source else "signed_out",
        "reason": refusal,
        "is_authenticated": bool(source),
    }


async def _poll(app: Any, flow_id: str, presets: list[LMProviderPreset]) -> tuple[str, str]:
    """``(state, reason)`` for a Copilot sign-in flow (polls GitHub at its own interval).

    ``unknown`` means this server holds no such flow (never started, already finished,
    or lost with a restart): that is not a failure, so callers answer with the account.
    """
    from clio_agent.gact.storage.oauth_application import SignInUnknownError

    if flow_id.startswith(HOST_FLOW_PREFIX):
        source, refusal = await asyncio.to_thread(_account_source, app)
        if source == "host":
            return "complete", ""
        return "failed", refusal or "Copilot login changed. Check GitHub Copilot again."
    service = await asyncio.to_thread(_storage, app)
    record = _account(service)
    if flow_id.startswith(READY_FLOW_PREFIX):
        if await asyncio.to_thread(service.auth.connected, record):
            return "complete", ""
        return "failed", "CLIO is no longer signed in to GitHub. Sign in again."
    try:
        approved = await asyncio.to_thread(service.auth.complete, record, flow_id, "")
    except SignInUnknownError:
        return "unknown", ""
    except (ValueError, PermissionError) as exc:
        return "failed", str(exc)
    if not approved:
        return "pending", ""
    _refresh_copilot(app, service, presets)
    return "complete", ""


async def copilot_status(
    preset: LMProviderPreset, flow_id: str, app: Any, presets: list[LMProviderPreset]
) -> dict[str, Any]:
    """Poll the device code: pending until GitHub reports it approved.

    Without a ``flow_id``, or with one this server does not hold (finished, or lost
    with a restart), there is no sign-in attempt to poll, so the answer is whether
    CLIO is signed in to GitHub (``signed_in`` / ``signed_out``), read from local
    state. A missing or unknown attempt is not an expired one; ``failed`` is kept
    for real failures of a flow the server knows.
    """
    del preset
    if not flow_id:
        return await _account_state(app)
    state, reason = await _poll(app, flow_id, presets)
    if state == "unknown":
        return await _account_state(app)
    return {"state": state, "reason": reason}


async def copilot_complete(
    preset: LMProviderPreset, body: dict[str, Any], app: Any, presets: list[LMProviderPreset]
) -> dict[str, Any]:
    """The device flow has nothing to paste: ``complete`` is one more poll."""
    del preset
    flow_id = str(body.get("flow_id", ""))
    state, reason = await _poll(app, flow_id, presets)
    if state == "unknown":
        account = await _account_state(app)
        state = "complete" if account["is_authenticated"] else "failed"
        reason = account["reason"]
    if state == "failed":
        error = (
            host_login.LOGIN_MISSING
            if flow_id.startswith(HOST_FLOW_PREFIX)
            else "github_auth_failed"
        )
        raise _error(401, error=error, message=reason)
    return {
        "is_authenticated": state == "complete",
        "instructions": "Signed in to GitHub. Checking Copilot."
        if state == "complete"
        else "Waiting for GitHub to confirm the code...",
    }
