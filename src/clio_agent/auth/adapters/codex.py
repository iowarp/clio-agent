"""Thin Codex adapter for the unified AuthEngine, backed by ``clio_agent.vault``."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from clio_schemas.vault import Bearer, Credential, VaultError

from clio_agent.auth.adapter import (
    AuthProviderAdapter,
    FlowBeginContext,
    FlowExchangeContext,
    ProbeContext,
)
from clio_agent.auth.adapters.model_probe import probe_model_targets
from clio_agent.auth.types import (
    AuthAdapterSpec,
    AuthError,
    AuthSubjectKey,
    BegunFlow,
    DevicePending,
    ProbeOutcome,
    StoredCredentialBundle,
)
from clio_agent.vault import get_vault


def _parse_iso_timestamp(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class CodexAuthAdapter(AuthProviderAdapter):
    """Unified adapter for Codex ChatGPT plan usage OAuth (browser loopback or paste)."""

    def __init__(self, dependent_targets: tuple[str, ...]) -> None:
        self._spec = AuthAdapterSpec(
            domain="model",
            provider_id="codex",
            display_name="Codex",
            methods=("redirect_oauth", "paste_code"),
            secret_key_prefix="provider-oauth/codex/",
            export_class="never",
            dependent_targets=dependent_targets,
            requires_data_access_guard=False,
            supports_sign_out=True,
        )

    @property
    def spec(self) -> AuthAdapterSpec:
        return self._spec

    def load_credential(
        self, key: AuthSubjectKey, store: Any = None, app: Any = None
    ) -> StoredCredentialBundle | None:
        del key, store, app
        vault = get_vault()
        try:
            entries = vault.list(provider="codex")
        except VaultError:
            return None
        if not entries:
            return None
        info = entries[0]
        expires_at = _parse_iso_timestamp(info.expires_at)
        access_token = ""
        refresh_token = ""
        try:
            cred = vault.get("codex")
            if isinstance(cred.secret, Bearer):
                access_token = cred.secret.token
                if cred.renewal is not None and cred.renewal.refresh_token:
                    refresh_token = cred.renewal.refresh_token
            if cred.expires_at is not None:
                expires_at = cred.expires_at.timestamp()
        except VaultError:
            # Expired or rejected entries still surface their metadata & expires_at.
            pass
        return StoredCredentialBundle(
            secret_key="provider-oauth/codex/default",
            payload={
                "account_id": info.account or "codex",
                "credential_id": info.id,
                "rejected_at": info.rejected_at,
            },
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            account_label=info.account or "Codex",
        )

    def save_credential(
        self,
        key: AuthSubjectKey,
        store: Any = None,
        app: Any = None,
        bundle: StoredCredentialBundle | None = None,
    ) -> None:
        del key, store, app
        if bundle is None:
            return
        cred = bundle.payload.get("credential")
        if isinstance(cred, Credential):
            get_vault().put(cred)

    def delete_credential(self, key: AuthSubjectKey, store: Any = None, app: Any = None) -> None:
        del key, store, app
        vault = get_vault()
        try:
            entries = vault.list(provider="codex")
        except VaultError:
            return
        for entry in entries:
            try:
                vault.sign_out(entry.id)
            except VaultError:
                continue

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        from clio_agent.providers.codex import login_flow  # noqa: PLC0415
        from clio_agent.providers.codex.oauth import OAuthError  # noqa: PLC0415

        method_in = (ctx.method or "browser").strip().lower()
        if method_in in ("device", "device_code"):
            raise AuthError(
                "Device-code sign-in is not supported for Codex; use browser sign-in instead.",
                status_code=400,
                error_code="unsupported_method",
            )
        try:
            methods = login_flow.start_login(method="browser", force=ctx.force)
        except OAuthError as exc:
            raise AuthError(str(exc), status_code=502, error_code="codex_auth_failed") from exc

        browser = methods.browser or {}
        return BegunFlow(
            flow_id=methods.flow_id,
            method="redirect_oauth",
            authorization_url=str(browser.get("authorization_url") or ""),
            loopback=bool(browser.get("loopback", False)),
            instructions=str(methods.instructions or ""),
            secret_state={"codex_flow_id": methods.flow_id},
        )

    def exchange_flow(self, ctx: FlowExchangeContext) -> StoredCredentialBundle | DevicePending:
        from clio_agent.providers.codex import login_flow  # noqa: PLC0415

        flow_id = str(ctx.secret_state.get("codex_flow_id") or ctx.flow_id)
        flow = login_flow.get_login_flow(flow_id)
        if flow is None:
            raise AuthError(
                "This sign-in attempt has expired. Start sign-in again.",
                status_code=404,
                error_code="flow_not_found",
            )
        paste = str(
            ctx.input_data.get("paste") or ctx.input_data.get("authorization_code") or ""
        ).strip()
        if paste:
            flow.submit_paste(paste)
        state, reason = flow.status()
        if state == "failed":
            login_flow.drop_login_flow(flow_id)
            raise AuthError(
                reason or "Codex sign-in failed.",
                status_code=401,
                error_code="codex_auth_failed",
            )
        if state != "complete":
            return DevicePending(interval_s=2.0)
        credential = flow.credential()
        login_flow.drop_login_flow(flow_id)
        if credential is None:
            raise AuthError(
                "Codex sign-in finished without credentials.",
                status_code=502,
                error_code="codex_auth_failed",
            )
        access_token = credential.secret.token if isinstance(credential.secret, Bearer) else ""
        refresh_token = (
            credential.renewal.refresh_token or "" if credential.renewal is not None else ""
        )
        expires_at = (
            credential.expires_at.timestamp() if credential.expires_at is not None else None
        )
        return StoredCredentialBundle(
            secret_key="provider-oauth/codex/default",
            payload={"credential": credential, "account_id": credential.account or "codex"},
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            account_label=credential.account or "Codex",
        )

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        return await probe_model_targets(
            ctx.app,
            self._spec.dependent_targets,
            display_name=self._spec.display_name,
        )
