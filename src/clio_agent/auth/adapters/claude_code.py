"""Thin Claude Code CLI adapter for the unified AuthEngine."""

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
    StoredCredentialBundle,
)
from clio_agent.secrets import SecretStore


class ClaudeCodeAuthAdapter(AuthProviderAdapter):
    """Unified adapter delegating interactive code paste to ``claude auth login``."""

    def __init__(self, dependent_targets: tuple[str, ...]) -> None:
        self._spec = AuthAdapterSpec(
            domain="model",
            provider_id="claude_code",
            display_name="Claude Code",
            methods=("paste_code",),
            secret_key_prefix="",
            export_class="never",
            dependent_targets=dependent_targets,
            requires_data_access_guard=False,
            supports_sign_out=False,
        )

    @property
    def spec(self) -> AuthAdapterSpec:
        return self._spec

    def _wait_s(self) -> float:
        from clio_agent.providers.model_discovery.claude_code import (  # noqa: PLC0415
            CLAUDE_CODE_AUTH_STATUS_TIMEOUT_S,
        )

        return CLAUDE_CODE_AUTH_STATUS_TIMEOUT_S

    def load_credential(
        self, key: AuthSubjectKey, store: SecretStore, app: Any
    ) -> StoredCredentialBundle | None:
        del key, store, app
        # Claude Code manages its own CLI credentials; check overlay readiness passively.
        try:
            from clio_agent.providers import model_discovery  # noqa: PLC0415

            overlay = model_discovery.overlay_models_wire("claude_code", "claude_code")
            if overlay and overlay.get("models"):
                return StoredCredentialBundle(
                    secret_key="",
                    payload={"managed_by": "claude_cli"},
                    account_label="Claude Code CLI",
                )
        except Exception:  # noqa: BLE001
            pass
        return None

    def save_credential(
        self, key: AuthSubjectKey, store: SecretStore, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        del key, store, app, bundle

    def delete_credential(self, key: AuthSubjectKey, store: SecretStore, app: Any) -> None:
        del key, store, app

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        del ctx
        from clio_agent.providers import claude_code_login_flow as login  # noqa: PLC0415
        from clio_agent.providers.model_discovery.claude_code import (  # noqa: PLC0415
            _resolve_claude_binary,
        )

        try:
            binary = _resolve_claude_binary()
            flow = login.start_login(binary, wait_s=self._wait_s())
        except Exception as exc:  # noqa: BLE001
            raise AuthError(
                str(exc), status_code=502, error_code="claude_code_auth_failed"
            ) from exc
        return BegunFlow(
            flow_id=flow.flow_id,
            method="paste_code",
            authorization_url=flow.url,
            loopback=False,
            instructions="Open the sign-in page, approve access, then paste the code it shows here.",
            secret_state={"claude_flow_id": flow.flow_id},
        )

    def exchange_flow(self, ctx: FlowExchangeContext) -> StoredCredentialBundle | DevicePending:
        from clio_agent.providers import claude_code_login_flow as login  # noqa: PLC0415

        flow_id = str(ctx.secret_state.get("claude_flow_id") or ctx.flow_id)
        flow = login.get_flow(flow_id)
        if flow is None:
            raise AuthError(
                "This sign-in attempt has ended. Start sign-in again.",
                status_code=404,
                error_code="flow_not_found",
            )
        code = str(
            ctx.input_data.get("paste") or ctx.input_data.get("authorization_code") or ""
        ).strip()
        if code:
            try:
                flow.submit_code(code)
            except login.ClaudeLoginError as exc:
                raise AuthError(str(exc), status_code=410, error_code="flow_not_found") from exc
            flow.exited.wait(self._wait_s())
        state, reason = flow.state()
        if state == "failed":
            raise AuthError(
                reason or "Claude Code sign-in failed.",
                status_code=401,
                error_code="claude_code_auth_failed",
            )
        if state == "pending":
            return DevicePending(interval_s=2.0)
        return StoredCredentialBundle(
            secret_key="",
            payload={"managed_by": "claude_cli"},
            account_label="Claude Code CLI",
        )

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        return await probe_model_targets(
            ctx.app,
            self._spec.dependent_targets,
            display_name=self._spec.display_name,
        )
