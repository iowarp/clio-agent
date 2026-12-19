"""Thin Codex Direct adapter for the unified AuthEngine."""

from __future__ import annotations

from typing import Any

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
    SignInMethod,
    StoredCredentialBundle,
)
from clio_agent.secrets import SecretStore


class CodexAuthAdapter(AuthProviderAdapter):
    """Unified adapter for Codex Direct OAuth (browser loopback, paste, or device code)."""

    def __init__(self, dependent_targets: tuple[str, ...]) -> None:
        self._spec = AuthAdapterSpec(
            domain="model",
            provider_id="codex",
            display_name="Codex",
            methods=("redirect_oauth", "device_code", "paste_code"),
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
        self, key: AuthSubjectKey, store: SecretStore, app: Any
    ) -> StoredCredentialBundle | None:
        del key, store, app
        from clio_agent.providers.codex.credentials import CodexCredentialStore  # noqa: PLC0415

        cred = CodexCredentialStore().load()
        if cred is None:
            return None
        return StoredCredentialBundle(
            secret_key="provider-oauth/codex/default",
            payload={"account_id": getattr(cred, "account_id", "") or "codex"},
            access_token=str(getattr(cred, "access_token", "") or ""),
            refresh_token=str(getattr(cred, "refresh_token", "") or ""),
            expires_at=getattr(cred, "expires_at", None),
            account_label=str(
                getattr(cred, "email", "") or getattr(cred, "account_id", "") or "Codex"
            ),
        )

    def save_credential(
        self, key: AuthSubjectKey, store: SecretStore, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        del key, store, app
        from clio_agent.providers.codex.credentials import CodexCredentialStore  # noqa: PLC0415

        cred = bundle.payload.get("credential")
        if cred is not None:
            CodexCredentialStore().save(cred)

    def delete_credential(self, key: AuthSubjectKey, store: SecretStore, app: Any) -> None:
        del key, store, app
        from clio_agent.providers.codex.credentials import CodexCredentialStore  # noqa: PLC0415

        CodexCredentialStore().logout()

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        from clio_agent.providers.codex import login_flow  # noqa: PLC0415
        from clio_agent.providers.codex.oauth import OAuthError  # noqa: PLC0415

        method_in = (ctx.method or "browser").strip().lower()
        codex_method = "device" if method_in in ("device", "device_code") else "browser"
        try:
            methods = login_flow.start_login(method=codex_method, force=ctx.force)
        except OAuthError as exc:
            raise AuthError(str(exc), status_code=502, error_code="codex_auth_failed") from exc

        browser = methods.browser or {}
        device = methods.device or {}
        chosen: SignInMethod = "device_code" if device else "redirect_oauth"
        return BegunFlow(
            flow_id=methods.flow_id,
            method=chosen,
            authorization_url=str(browser.get("authorization_url") or ""),
            loopback=bool(browser.get("loopback", False)),
            user_code=str(device.get("user_code") or ""),
            verification_url=str(device.get("verification_url") or ""),
            interval_s=float(device.get("interval") or 5.0),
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
        return StoredCredentialBundle(
            secret_key="provider-oauth/codex/default",
            payload={"credential": credential},
            access_token=str(getattr(credential, "access_token", "") or ""),
            refresh_token=str(getattr(credential, "refresh_token", "") or ""),
            expires_at=getattr(credential, "expires_at", None),
            account_label=str(getattr(credential, "email", "") or "Codex"),
        )

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        return await probe_model_targets(
            ctx.app,
            self._spec.dependent_targets,
            display_name=self._spec.display_name,
        )
