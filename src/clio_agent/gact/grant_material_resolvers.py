"""Workstation-side fallback credential resolvers for :class:`clio_agent.grants.LocalIssuer`.

Thin seam between the self-contained :mod:`clio_agent.grants` package and the
workstation's provider/CLI credential readers. Invoked ONLY when ``SecretStore``
does not already hold a stored credential for the requested provider, and always
honours ``SecretStoragePolicy`` locks (``allow_env_credential_seeding``).

Security invariants:
- Never returns refresh tokens for OAuth providers (``access_token_only``).
- Never forwards raw long-lived API keys over remote streams: any ``api_key``
  returned for a ``gateway_proxy`` provider is automatically wrapped into an
  ephemeral RAM-only ``gateway_ticket`` by :class:`LocalIssuer`.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from clio_agent.grants.local_issuer import (
    LocalIssuer,
    MaterialResolution,
    MaterialResolveContext,
)
from clio_agent.secrets import env_credentials_allowed

__all__ = [
    "ensure_workstation_grant_resolvers_registered",
    "workstation_fallback_material_resolver",
]


def _resolve_copilot_or_github(ctx: MaterialResolveContext) -> MaterialResolution | None:
    from clio_agent.providers.copilot.auth import gh_cli_token  # noqa: PLC0415

    # Prefer CLIO's stored GitHub OAuth account if present under storage-oauth/github/
    # (when provider_id == "copilot", its SecretStore prefix is storage-oauth/github/).
    token = gh_cli_token()
    if not token:
        return None
    now = time.time()
    return MaterialResolution(
        credential=token,
        credential_type="bearer",
        expires_at_s=now + float(ctx.spec.default_ttl_s),
        headers={"Authorization": f"Bearer {token}"},
    )


def _resolve_codex(ctx: MaterialResolveContext) -> MaterialResolution | None:
    from clio_agent.providers.codex.credentials import (  # noqa: PLC0415
        CodexCredentialStore,
        codex_cli_auth_path,
        codex_cli_signed_in,
    )

    now = time.time()
    store = CodexCredentialStore()
    if store.is_signed_in():
        try:
            cred = store.get_valid_credential()
        except Exception:  # noqa: BLE001
            cred = None
        if cred is not None and cred.access_token:
            exp_s = (
                float(cred.expires_at_ms) / 1000.0
                if cred.expires_at_ms > 0
                else (now + float(ctx.spec.default_ttl_s))
            )
            headers = {"Authorization": f"Bearer {cred.access_token}"}
            if cred.account_id:
                headers["chatgpt-account-id"] = cred.account_id
            return MaterialResolution(
                credential=cred.access_token,
                credential_type="bearer",
                expires_at_s=exp_s,
                headers=headers,
            )

    if not codex_cli_signed_in():
        return None
    try:
        raw = json.loads(codex_cli_auth_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    tokens = raw.get("tokens") if isinstance(raw, dict) else None
    if not isinstance(tokens, dict):
        return None
    access_token = str(tokens.get("access_token") or "").strip()
    account_id = str(tokens.get("account_id") or "").strip()
    if not access_token:
        return None
    headers = {"Authorization": f"Bearer {access_token}"}
    if account_id:
        headers["chatgpt-account-id"] = account_id
    return MaterialResolution(
        credential=access_token,
        credential_type="bearer",
        expires_at_s=now + float(ctx.spec.default_ttl_s),
        headers=headers,
    )


def _claude_cli_credentials_path() -> Path:
    cfg = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    base = Path(cfg) if cfg else (Path.home() / ".claude")
    return base / ".credentials.json"


def _resolve_claude_code(ctx: MaterialResolveContext) -> MaterialResolution | None:
    now = time.time()
    if env_credentials_allowed():
        env_tok = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").strip()
        if env_tok:
            return MaterialResolution(
                credential=env_tok,
                credential_type="bearer",
                expires_at_s=now + float(ctx.spec.default_ttl_s),
                headers={"Authorization": f"Bearer {env_tok}"},
            )
    cred_path = _claude_cli_credentials_path()
    if not cred_path.is_file():
        return None
    try:
        data = json.loads(cred_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    oauth = data.get("claudeAiOauth") if isinstance(data, dict) else None
    if not isinstance(oauth, dict):
        return None
    access_token = str(oauth.get("accessToken") or "").strip()
    if not access_token:
        return None
    exp_raw = oauth.get("expiresAt")
    if isinstance(exp_raw, (int, float)) and exp_raw > 0:
        exp_s = float(exp_raw) / 1000.0 if exp_raw > 1e11 else float(exp_raw)
    else:
        exp_s = now + float(ctx.spec.default_ttl_s)
    return MaterialResolution(
        credential=access_token,
        credential_type="bearer",
        expires_at_s=exp_s,
        headers={"Authorization": f"Bearer {access_token}"},
    )


def _resolve_argonne(ctx: MaterialResolveContext) -> MaterialResolution | None:
    """Resolve or refresh a short-lived ALCF Globus access token on the workstation.

    Refresh tokens remain strictly in the workstation OS secret store and are
    never returned. Only the short-lived bearer access token for the ALCF
    inference gateway resource server is minted.
    """
    if ctx.issuer_location == "in_process_local":
        return None
    from clio_agent.providers import argonne_auth  # noqa: PLC0415

    now = time.time()
    target_rs = (ctx.resource_server or argonne_auth.GATEWAY_CLIENT_ID).strip()
    token = ""
    exp_s = now + float(ctx.spec.default_ttl_s)

    # Check if the stored map already has a live token with sufficient TTL before
    # triggering a workstation refresh.
    stored = argonne_auth._load_stored_argonne_map()
    if isinstance(stored, dict):
        rs_entry = stored.get(target_rs)
        if isinstance(rs_entry, dict):
            raw_tok = str(rs_entry.get("access_token") or "").strip()
            raw_exp = rs_entry.get("expires_at_seconds")
            if raw_tok and isinstance(raw_exp, (int, float)):
                margin = max(float(ctx.min_ttl_s), 60.0)
                if float(raw_exp) - now >= margin:
                    token = raw_tok
                    exp_s = float(raw_exp)

    if not token:
        try:
            token = argonne_auth.get_access_token(
                force_refresh=bool(stored),
                allow_interactive=False,
            )
        except Exception:  # noqa: BLE001
            token = ""
        if not token:
            return None
        # Re-read the refreshed expiry from SecretStore (never reading refresh_token).
        refreshed_map = argonne_auth._load_stored_argonne_map()
        if isinstance(refreshed_map, dict):
            rs_entry = refreshed_map.get(target_rs)
            if isinstance(rs_entry, dict):
                raw_exp = rs_entry.get("expires_at_seconds")
                if isinstance(raw_exp, (int, float)) and float(raw_exp) > now:
                    exp_s = float(raw_exp)

    return MaterialResolution(
        credential=token,
        credential_type="bearer",
        expires_at_s=exp_s,
        headers={"Authorization": f"Bearer {token}"},
    )


def _resolve_gateway_cloud_key(ctx: MaterialResolveContext) -> MaterialResolution | None:
    if not env_credentials_allowed():
        return None
    from clio_agent.providers.credentials import _CLOUD_API_KEY_ENV  # noqa: PLC0415

    env_var = _CLOUD_API_KEY_ENV.get(ctx.provider_id.strip().lower())
    if not env_var:
        return None
    key = os.environ.get(env_var, "").strip()
    if not key:
        return None
    now = time.time()
    return MaterialResolution(
        credential=key,
        credential_type="api_key",
        expires_at_s=now + float(ctx.spec.default_ttl_s),
    )


def workstation_fallback_material_resolver(
    ctx: MaterialResolveContext,
) -> MaterialResolution | None:
    """Resolve workstation CLI/env credentials when ``SecretStore`` has no entry.

    Dispatches by the declarative ``ProviderAuthSpec`` (never leaking refresh
    tokens or long-lived API keys over remote streams).
    """
    pid = ctx.provider_id.strip().lower()
    if pid == "argonne":
        return _resolve_argonne(ctx)
    if pid in {"copilot", "github"}:
        return _resolve_copilot_or_github(ctx)
    if pid == "codex":
        return _resolve_codex(ctx)
    if pid == "claude_code":
        return _resolve_claude_code(ctx)
    if ctx.spec.mode == "gateway_proxy":
        return _resolve_gateway_cloud_key(ctx)
    return None


def ensure_workstation_grant_resolvers_registered(issuer: LocalIssuer) -> None:
    """Attach workstation material resolvers onto ``issuer`` (idempotent)."""
    issuer.register_material_resolver("argonne", _resolve_argonne)
    issuer.register_fallback_material_resolver(workstation_fallback_material_resolver)
