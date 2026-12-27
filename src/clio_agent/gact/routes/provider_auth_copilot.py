"""GitHub Copilot adapter for the generic ``POST /v1/providers/{id}/auth`` interface.

Copilot has no sign-in of its own. The Copilot row hands sign-in to the same
GitHub App device flow Settings > Sources uses
(:mod:`clio_agent.gact.storage.github_oauth`) and writes the same account-vault
entry, so one GitHub sign-in in CLIO covers sources, the agent's ``gh`` and Copilot: all
three read it through :mod:`clio_agent.gact.storage.github_link`.

``start`` returns the device code, or, when CLIO is already signed in to
GitHub, a flow that is complete as soon as it is polled (the account is reused,
not asked for again). ``status``/``complete`` poll GitHub for the code's
approval. There is no Copilot logout: signing out of GitHub happens once, in
Settings > Sources, and that drops the Copilot sessions too
(:func:`install_copilot_token_source`).
"""

from __future__ import annotations

import importlib.util
from typing import Any

from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.provider_catalog_snapshot import invalidate_provider
from clio_agent.gact.types import LMProviderPreset

__all__ = [
    "copilot_handshake_gate",
    "copilot_readiness",
    "copilot_readiness_async",
    "copilot_vault_connected",
    "install_copilot_token_source",
]

_GITHUB = "github"
_Readiness = tuple[str, str, bool, str]


def _github_grant_changed() -> None:
    """GitHub signed out, refused the token or was granted again: Copilot is unverified.

    Releases the sessions holding the old token and marks the cached Copilot model
    list as belonging to the previous grant, so the row is never shown ready for an
    account that has not been checked.
    """
    from datetime import datetime, timezone  # noqa: PLC0415

    from clio_agent.gact.external_agents.proxy_session import (  # noqa: PLC0415
        invalidate_all_proxy_grants,
    )
    from clio_agent.providers.copilot.sessions import SESSION_POOL  # noqa: PLC0415
    from clio_agent.providers.model_discovery.overlay import update_entry_fields  # noqa: PLC0415

    SESSION_POOL.release_all()
    invalidate_all_proxy_grants()
    update_entry_fields("copilot", {"account_changed_at": datetime.now(timezone.utc).isoformat()})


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
        from datetime import UTC, datetime  # noqa: PLC0415

        from clio_schemas.vault import (  # noqa: PLC0415
            Bearer,
            CredentialExpired,
            VaultError,
        )

        from clio_agent.vault import SecretVaultLockedError, get_vault  # noqa: PLC0415

        vault = get_vault()
        if vault.identity.role == "site":
            try:
                cred = auth.get_vault_copilot_credential()
            except (CredentialExpired, VaultError) as exc:
                raise PermissionError(str(exc)) from exc
            if cred is None or not isinstance(cred.secret, Bearer) or not cred.secret.token.strip():
                raise PermissionError("No delegated GitHub Copilot credential in this site vault.")
            rem = 86400
            if cred.expires_at is not None:
                rem = int((cred.expires_at - datetime.now(UTC)).total_seconds())
                if rem <= 0:
                    raise PermissionError("Delegated GitHub Copilot credential has expired.")
                rem = max(rem, auth.RUNTIME_MIN_TOKEN_LIFETIME_S + 60)
            return cred.secret.token.strip(), max(1, rem)

        # Prefer an explicit vaulted Copilot credential first, then CLIO's linked
        # GitHub vault account (never fall back to external CLI credentials).
        if vault.posture().locked and (
            vault.list(provider=_GITHUB) or vault.list(provider="copilot")
        ):
            raise SecretVaultLockedError(
                "The encrypted credential vault is locked. Unlock it in Security settings to use GitHub Copilot."
            )
        active_copilot = [
            e
            for e in vault.list(provider="copilot", include_external=False)
            if e.rejected_at is None
        ]
        if active_copilot:
            cred = auth.get_vault_copilot_credential()
            if cred is not None and isinstance(cred.secret, Bearer) and cred.secret.token.strip():
                return cred.secret.token.strip(), 86400
        # The one GitHub link; an unusable one raises its typed reason (a PermissionError).
        return link.credential(COPILOT, refresh_within=auth.TOKEN_REFRESH_LEAD_S)

    auth.set_token_source(token)
    service.github.on_client_dropped(_github_grant_changed)


def _refresh_copilot(app: Any, service: Any, presets: list[LMProviderPreset]) -> None:
    """A new GitHub grant: drop clients holding the old one, re-check the Copilot rows."""
    service.github.clear()
    for preset in (p for p in presets if p.provider == "copilot"):
        invalidate_provider(app, preset.id)


def copilot_vault_connected(app: Any) -> bool:
    """Return True when CLIO's vault holds a usable GitHub account grant.

    Works both before and after ``app.state.connected_storage`` lazily mounts,
    and returns ``False`` when the vault is locked or policy-blocked.
    """
    from clio_schemas.vault import VaultError  # noqa: PLC0415

    from clio_agent.providers.copilot import auth as copilot_auth  # noqa: PLC0415
    from clio_agent.vault import get_vault  # noqa: PLC0415

    vault = get_vault()
    if vault.identity.role == "site":
        try:
            return copilot_auth.get_vault_copilot_credential() is not None
        except VaultError:
            return False
    posture = vault.posture()
    if posture.locked or posture.active_backend == "policy_blocked":
        return False
    if any(
        entry.rejected_at is None
        for entry in vault.list(provider="copilot", include_external=False)
    ):
        return True
    service = getattr(app.state, "connected_storage", None)
    if service is not None:
        return bool(
            service.auth.account_connected(service.principal, service.store.clio_id, _GITHUB)
        )
    entries = vault.list(provider=_GITHUB)
    return any(entry.rejected_at is None for entry in entries)


def copilot_readiness(app: Any, *, ignore_startup: bool = False) -> _Readiness:
    """``(status, message, verified, default_model)`` for the Copilot row.

    Ready only when CLIO is signed in to GitHub AND a ``list_models()`` read under
    that sign-in has succeeded and is still fresh: a signed-in account without a
    seat (or with the CLI policy off) never shows as ready. Reads only local
    state, never the network.
    """
    return _read_copilot_state(app) or _unverified_readiness(app, ignore_startup)


async def copilot_readiness_async(app: Any, *, ignore_startup: bool = False) -> _Readiness:
    """Read local state off-loop, then inspect the startup task on its owning loop."""
    result = await run_off_loop(_read_copilot_state, app)
    return result or _unverified_readiness(app, ignore_startup)


def _read_copilot_state(app: Any) -> _Readiness | None:
    """Return None only for a signed-in account awaiting model verification."""
    from clio_agent.providers import model_discovery  # noqa: PLC0415
    from clio_agent.providers.copilot.errors import COPILOT_SIGNED_OUT_MESSAGE  # noqa: PLC0415
    from clio_agent.providers.support_restore import missing_support_status  # noqa: PLC0415
    from clio_agent.vault import get_vault  # noqa: PLC0415

    if importlib.util.find_spec("copilot") is None:
        return (*missing_support_status("copilot"), False, "")
    vault = get_vault()
    if vault.posture().locked and (vault.list(provider=_GITHUB) or vault.list(provider="copilot")):
        return (
            "auth_required",
            "The encrypted credential vault is locked. Unlock it in Security settings to use GitHub Copilot.",
            False,
            "",
        )
    if not copilot_vault_connected(app):
        return "auth_required", COPILOT_SIGNED_OUT_MESSAGE, False, ""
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
    return None


def _unverified_readiness(app: Any, ignore_startup: bool) -> _Readiness:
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

    status, message, verified, _ = await copilot_readiness_async(app)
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
        status, message, verified, _ = await copilot_readiness_async(app, ignore_startup=True)
    if verified:
        return None
    return _unverified_handshake(
        message,
        connectivity="unreachable" if status == "install_required" else "skipped",
        auth="missing" if status in {"auth_required", "install_required"} else "deferred",
        at=datetime.now(timezone.utc).isoformat(),
    )
