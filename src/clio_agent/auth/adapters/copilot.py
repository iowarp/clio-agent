"""Thin GitHub Copilot adapter for the unified AuthEngine.

Shares the GitHub device-code account grant in ``storage-oauth/github/`` so one
GitHub sign-in covers Sources, ``gh`` CLI, and GitHub Copilot simultaneously.
"""

from __future__ import annotations

import os
import secrets
from typing import Any

from clio_schemas.vault import Bearer, VaultError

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
from clio_agent.providers.dependencies import ProviderDependencyInstallError, ensure_copilot_support
from clio_agent.vault import Vault

READY_FLOW_PREFIX = "github-account-ready:"


class CopilotAuthAdapter(AuthProviderAdapter):
    """Unified adapter for GitHub Copilot (reusing CLIO's GitHub OAuth account)."""

    def __init__(self, dependent_targets: tuple[str, ...]) -> None:
        self._spec = AuthAdapterSpec(
            domain="model",
            provider_id="copilot",
            display_name="GitHub Copilot",
            methods=("device_code",),
            secret_key_prefix="github/",
            export_class="access_token_only",
            dependent_targets=dependent_targets,
            requires_data_access_guard=False,
            supports_sign_out=False,
            grant_provider_id="github",
            shared_subject_id="storage:github:default",
        )

    @property
    def spec(self) -> AuthAdapterSpec:
        return self._spec

    def _storage(self, app: Any) -> Any:
        service = getattr(getattr(app, "state", None), "connected_storage", None)
        if service is None:
            raise AuthError(
                "GitHub sign-in is not available on this CLIO.",
                status_code=503,
                error_code="github_sign_in_unavailable",
            )
        return service

    def load_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any
    ) -> StoredCredentialBundle | None:
        del key
        for provider in ("copilot", "github"):
            try:
                cred = store.get(provider)
            except VaultError:
                cred = None
            if cred is not None and isinstance(cred.secret, Bearer) and cred.secret.token:
                return StoredCredentialBundle(
                    secret_key=cred.id,
                    payload={"source": "vault"},
                    access_token=cred.secret.token,
                    expires_at=cred.expires_at.timestamp() if cred.expires_at is not None else None,
                    account_label="GitHub account",
                )
        if os.environ.get("CLIO_VAULT_DIR", "").strip():
            return None
        from clio_agent.gact.routes.provider_auth_copilot import copilot_vault_connected  # noqa: PLC0415
        from clio_agent.providers.copilot import auth as copilot_auth  # noqa: PLC0415

        if copilot_vault_connected(app):
            return StoredCredentialBundle(
                secret_key="github/default",
                payload={"source": "github_account"},
                account_label="GitHub account",
            )
        if copilot_auth.gh_cli_token():
            return StoredCredentialBundle(
                secret_key="",
                payload={"source": "gh_cli"},
                account_label="gh CLI",
            )
        return None

    def save_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        del key, store, bundle
        service = getattr(getattr(app, "state", None), "connected_storage", None)
        if service is not None:
            service.github.clear()

    def delete_credential(self, key: AuthSubjectKey, store: Vault, app: Any) -> None:
        del app
        store.sign_out(f"copilot/{key.account_key or 'default'}")

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        try:
            installed = ensure_copilot_support()
        except ProviderDependencyInstallError as exc:
            raise AuthError(
                f"CLIO could not install GitHub Copilot support on this agent: {exc}",
                status_code=503,
                error_code="dependency_install_failed",
            ) from exc

        service = self._storage(ctx.app)
        if service.auth.account_connected(service.principal, service.store.clio_id, "github"):
            fid = f"{READY_FLOW_PREFIX}{secrets.token_urlsafe(12)}"
            return BegunFlow(
                flow_id=fid,
                method="device_code",
                interval_s=1.0,
                instructions=(
                    ("Installed GitHub Copilot support. " if installed else "")
                    + "Using your signed-in GitHub account. Checking Copilot access."
                ),
                secret_state={"already_connected": True},
            )

        record = service.auth.account_login(service.principal, service.store.clio_id, "github")
        started = service.auth.start(record)
        return BegunFlow(
            flow_id=str(started.get("flow_id") or secrets.token_urlsafe(16)),
            method="device_code",
            user_code=str(started.get("user_code") or ""),
            verification_url=str(started.get("authorization_url") or ""),
            interval_s=float(started.get("interval") or 5.0),
            expires_in_s=float(started.get("expires_in") or 900.0),
            instructions=(
                ("Installed GitHub Copilot support. " if installed else "")
                + "Enter the code on GitHub to sign in."
            ),
            secret_state={"storage_flow_id": str(started.get("flow_id") or "")},
        )

    def exchange_flow(self, ctx: FlowExchangeContext) -> StoredCredentialBundle | DevicePending:
        service = self._storage(ctx.app)
        if ctx.secret_state.get("already_connected") or ctx.flow_id.startswith(READY_FLOW_PREFIX):
            return StoredCredentialBundle(
                secret_key="storage-oauth/github/",
                payload={"source": "github_account"},
                account_label="GitHub account",
            )
        storage_flow_id = str(ctx.secret_state.get("storage_flow_id") or ctx.flow_id)
        record = service.auth.account_login(service.principal, service.store.clio_id, "github")
        try:
            completed = bool(service.auth.complete(record, storage_flow_id, ""))
        except Exception as exc:  # noqa: BLE001
            raise AuthError(str(exc), status_code=401, error_code="copilot_auth_failed") from exc

        if not completed:
            return DevicePending(interval_s=5.0)
        service.github.clear()
        return StoredCredentialBundle(
            secret_key="storage-oauth/github/",
            payload={"source": "github_account"},
            account_label="GitHub account",
        )

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        return await probe_model_targets(
            ctx.app,
            self._spec.dependent_targets,
            display_name=self._spec.display_name,
        )
