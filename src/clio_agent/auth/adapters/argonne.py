"""Thin ALCF (Argonne / Globus) adapter for the unified AuthEngine.

Supplies only what is truly ALCF's own: Globus Auth scopes/endpoints, PKCE paste-code
exchange, refresh, revocation, and the ALCF inference catalog probe. All lifecycle
state, pending-flow durability, Credential Manager storage, and SSE push live in
:class:`~clio_agent.auth.engine.AuthEngine`.
"""

from __future__ import annotations

import secrets
import time
from datetime import UTC, datetime
from typing import Any

from clio_schemas.vault import (
    Bearer,
    Credential,
    Renewal,
    SignedInOrigin,
    Upkeep,
    VaultError,
)

from clio_agent.auth.adapter import (
    AuthProviderAdapter,
    FlowBeginContext,
    FlowExchangeContext,
    ProbeContext,
    RefreshContext,
    RevokeContext,
)
from clio_agent.auth.adapters.model_probe import probe_model_targets
from clio_agent.auth.types import (
    AuthAdapterSpec,
    AuthEndpoints,
    AuthError,
    AuthSubjectKey,
    BegunFlow,
    ProbeOutcome,
    StoredCredentialBundle,
)
from clio_agent.providers import argonne_auth
from clio_agent.providers.dependencies import ProviderDependencyInstallError, ensure_argonne_support
from clio_agent.vault import Vault

_CRED_ID = "argonne/default"


class ArgonneAuthAdapter(AuthProviderAdapter):
    """Unified auth adapter for all ALCF inference clusters (Sophia, Polaris, Aurora)."""

    def __init__(self, dependent_targets: tuple[str, ...]) -> None:
        self._spec = AuthAdapterSpec(
            domain="model",
            provider_id="argonne",
            display_name="ALCF (Argonne)",
            methods=("paste_code",),
            scopes=(argonne_auth.GATEWAY_SCOPE, "openid"),
            endpoints=AuthEndpoints(
                authorize_url="https://auth.globus.org/v2/oauth2/authorize",
                token_url="https://auth.globus.org/v2/oauth2/token",
                revoke_url="https://auth.globus.org/v2/oauth2/revoke",
            ),
            secret_key_prefix=_CRED_ID,
            export_class="access_token_only",
            dependent_targets=dependent_targets,
            requires_data_access_guard=False,
            supports_sign_out=True,
        )

    @property
    def spec(self) -> AuthAdapterSpec:
        return self._spec

    def _bundle_from_map(self, by_rs: dict[str, dict[str, Any]]) -> StoredCredentialBundle | None:
        if not by_rs:
            return None
        gw = by_rs.get(argonne_auth.GATEWAY_CLIENT_ID) or next(iter(by_rs.values()), {})
        if not isinstance(gw, dict):
            return None
        exp = gw.get("expires_at_seconds")
        expires_at = float(exp) if isinstance(exp, (int, float)) else None
        return StoredCredentialBundle(
            secret_key=_CRED_ID,
            payload=by_rs,
            access_token=str(gw.get("access_token") or ""),
            refresh_token=str(gw.get("refresh_token") or ""),
            expires_at=expires_at,
            scopes=self._spec.scopes,
            account_label=str(gw.get("account_label") or "ALCF Globus"),
        )

    def load_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any
    ) -> StoredCredentialBundle | None:
        del key, app
        try:
            cred = store.get("argonne")
        except VaultError:
            return None
        if not isinstance(cred.secret, Bearer) or not cred.secret.token:
            return None
        expires_at = cred.expires_at.timestamp() if cred.expires_at is not None else None
        refresh_token = cred.renewal.refresh_token if cred.renewal is not None else ""
        by_rs: dict[str, dict[str, Any]] = {
            argonne_auth.GATEWAY_CLIENT_ID: {
                "access_token": cred.secret.token,
                "refresh_token": refresh_token,
                "expires_at_seconds": int(expires_at) if expires_at is not None else None,
            }
        }
        return StoredCredentialBundle(
            secret_key=cred.id,
            payload=by_rs,
            access_token=cred.secret.token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            scopes=self._spec.scopes,
            account_label="ALCF Globus",
        )

    def save_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        del key, app
        expires_dt = (
            datetime.fromtimestamp(bundle.expires_at, tz=UTC)
            if bundle.expires_at is not None
            else None
        )
        renewal: Renewal | None = None
        upkeep = Upkeep.NOTHING
        if bundle.refresh_token:
            renewal = Renewal(
                refresh_token=bundle.refresh_token,
                token_endpoint="https://auth.globus.org/v2/oauth2/token",
                client_id=argonne_auth.AUTH_CLIENT_ID,
                scopes=list(self._spec.scopes),
                extra_params={"resource_server": argonne_auth.GATEWAY_CLIENT_ID},
                renewer="globus_oauth",
            )
            upkeep = Upkeep.ITSELF
        store.put(
            Credential(
                id=_CRED_ID,
                provider="argonne",
                account="default",
                kind="globus_pkce",
                secret=Bearer(token=bundle.access_token or ""),
                expires_at=expires_dt,
                upkeep=upkeep,
                renewal=renewal,
                origin=SignedInOrigin(),
                updated_at=datetime.now(UTC),
            )
        )

    def delete_credential(self, key: AuthSubjectKey, store: Vault, app: Any) -> None:
        del key, app
        store.sign_out(_CRED_ID)

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        try:
            installed_support = ensure_argonne_support()
        except ProviderDependencyInstallError as exc:
            raise AuthError(
                f"CLIO could not install ALCF sign-in support on the connected agent: {exc}",
                status_code=503,
                error_code="dependency_install_failed",
            ) from exc

        globus_sdk = argonne_auth._require_globus()
        client = globus_sdk.NativeAppAuthClient(
            argonne_auth.AUTH_CLIENT_ID,
            app_name=argonne_auth.APP_NAME,
        )
        client.oauth2_start_flow(
            requested_scopes=[argonne_auth.GATEWAY_SCOPE, "openid"],
            refresh_tokens=True,
            prefill_named_grant=argonne_auth.APP_NAME,
        )
        authorize_kwargs: dict[str, Any] = argonne_auth._session_requirements()
        if ctx.force:
            authorize_kwargs["prompt"] = "login"
        authorization_url = client.oauth2_get_authorize_url(**authorize_kwargs)

        flow_mgr = getattr(client, "current_oauth2_flow_manager", None)
        verifier = str(getattr(flow_mgr, "verifier", "") or "")
        redirect_uri = str(getattr(flow_mgr, "redirect_uri", "") or "")

        flow_id = secrets.token_urlsafe(32)
        instructions = (
            "Installed ALCF sign-in support on this agent. " if installed_support else ""
        ) + "Continue in Globus, then paste the authorization code here."
        return BegunFlow(
            flow_id=flow_id,
            method="paste_code",
            authorization_url=authorization_url,
            loopback=False,
            expires_in_s=15 * 60,
            instructions=instructions,
            secret_state={
                "verifier": verifier,
                "redirect_uri": redirect_uri,
            },
        )

    def exchange_flow(self, ctx: FlowExchangeContext) -> StoredCredentialBundle:
        code = str(
            ctx.input_data.get("authorization_code")
            or ctx.input_data.get("paste")
            or ctx.input_data.get("code")
            or ""
        ).strip()
        if not code:
            raise AuthError(
                "The Globus authorization code is required.",
                status_code=400,
                error_code="invalid_request",
            )

        verifier = str(ctx.secret_state.get("verifier") or "")
        redirect_uri = str(ctx.secret_state.get("redirect_uri") or "")
        if not verifier:
            raise AuthError(
                "This Globus sign-in expired. Start sign-in again.",
                status_code=404,
                error_code="flow_not_found",
            )

        globus_sdk = argonne_auth._require_globus()
        client = globus_sdk.NativeAppAuthClient(
            argonne_auth.AUTH_CLIENT_ID,
            app_name=argonne_auth.APP_NAME,
        )
        client.oauth2_start_flow(
            requested_scopes=[argonne_auth.GATEWAY_SCOPE, "openid"],
            refresh_tokens=True,
            prefill_named_grant=argonne_auth.APP_NAME,
            redirect_uri=redirect_uri or None,
        )
        # Re-hydrate exact PKCE verifier stored durably in PendingFlowStore.
        flow_mgr = client.current_oauth2_flow_manager
        flow_mgr.verifier = verifier
        try:
            response = client.oauth2_exchange_code_for_tokens(code)
        except Exception as exc:  # noqa: BLE001
            raise AuthError(
                str(exc),
                status_code=401,
                error_code="argonne_auth_failed",
            ) from exc

        by_rs_raw = getattr(response, "by_resource_server", {}) or {}
        by_rs = {str(rs): dict(data) for rs, data in by_rs_raw.items() if isinstance(data, dict)}
        bundle = self._bundle_from_map(by_rs)
        if bundle is None:
            raise AuthError(
                "Globus did not return an ALCF gateway token.",
                status_code=502,
                error_code="argonne_auth_failed",
            )
        return bundle

    def refresh_credential(self, ctx: RefreshContext) -> StoredCredentialBundle | None:
        if not ctx.bundle.refresh_token:
            return None
        globus_sdk = argonne_auth._require_globus()
        client = globus_sdk.NativeAppAuthClient(
            argonne_auth.AUTH_CLIENT_ID,
            app_name=argonne_auth.APP_NAME,
        )
        try:
            response = client.oauth2_refresh_token(ctx.bundle.refresh_token)
        except Exception as exc:  # noqa: BLE001
            raise AuthError(
                str(exc),
                status_code=401,
                error_code="credential_expired",
            ) from exc

        merged = dict(ctx.bundle.payload)
        by_rs_raw = getattr(response, "by_resource_server", {}) or {}
        for rs, data in by_rs_raw.items():
            if isinstance(data, dict):
                entry = dict(data)
                if "expires_at_seconds" not in entry and isinstance(
                    entry.get("expires_in"), (int, float)
                ):
                    entry["expires_at_seconds"] = int(time.time() + float(entry["expires_in"]))
                merged[str(rs)] = entry
        return self._bundle_from_map(merged)

    def revoke_remote(self, ctx: RevokeContext) -> None:
        # Vault.sign_out handles upstream Globus revocation when delete_credential runs.
        del ctx

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        return await probe_model_targets(
            ctx.app,
            self._spec.dependent_targets,
            display_name=self._spec.display_name,
        )
