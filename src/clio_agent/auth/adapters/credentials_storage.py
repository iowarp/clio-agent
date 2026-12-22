"""Thin credential-based data-source adapters (Obsidian Sync, S3, SFTP)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from clio_schemas.vault import (
    Credential,
    KeyPair,
    SignedInOrigin,
    Upkeep,
    VaultError,
)

from clio_agent.auth.adapter import (
    AuthProviderAdapter,
    FlowBeginContext,
    FlowExchangeContext,
    ProbeContext,
)
from clio_agent.auth.types import (
    AuthAdapterSpec,
    AuthError,
    AuthSubjectKey,
    BegunFlow,
    CredentialFieldSpec,
    ProbeAuthRejected,
    ProbeFailed,
    ProbeOutcome,
    ProbeReady,
    StoredCredentialBundle,
)
from clio_agent.vault import Vault


class ObsidianAuthAdapter(AuthProviderAdapter):
    """Unified adapter for the managed Obsidian Sync client (email/password + optional MFA)."""

    def __init__(self) -> None:
        self._spec = AuthAdapterSpec(
            domain="storage",
            provider_id="obsidian",
            display_name="Obsidian Sync",
            methods=("credentials",),
            secret_key_prefix="obsidian/",
            export_class="never",
            requires_data_access_guard=True,
            supports_sign_out=True,
            fields=(
                CredentialFieldSpec(name="email", label="Email", field_type="email", required=True),
                CredentialFieldSpec(
                    name="password", label="Password", field_type="password", required=True
                ),
                CredentialFieldSpec(
                    name="mfa",
                    label="Two-factor code",
                    field_type="text",
                    required=False,
                    placeholder="Optional 6-digit MFA code",
                ),
            ),
        )

    @property
    def spec(self) -> AuthAdapterSpec:
        return self._spec

    def _account(self, app: Any) -> Any:
        service = getattr(getattr(app, "state", None), "connected_storage", None)
        account = getattr(service, "obsidian_account", None) if service is not None else None
        if account is None:
            raise AuthError(
                "Obsidian Sync is not available on this CLIO.",
                status_code=503,
                error_code="obsidian_unavailable",
            )
        return account

    def load_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any
    ) -> StoredCredentialBundle | None:
        del key, store
        service = getattr(getattr(app, "state", None), "connected_storage", None)
        account = getattr(service, "obsidian_account", None) if service is not None else None
        if account is None:
            return None
        status = account.status()
        if not status.get("authenticated"):
            return None
        return StoredCredentialBundle(
            secret_key="obsidian/auth_token",
            payload={"authenticated": True, "version": status.get("version", "")},
            account_label="Obsidian Sync",
        )

    def save_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        # Official Obsidian client persists its own user-ACL auth_token file during login().
        del key, store, app, bundle

    def delete_credential(self, key: AuthSubjectKey, store: Vault, app: Any) -> None:
        del key, store
        service = getattr(getattr(app, "state", None), "connected_storage", None)
        account = getattr(service, "obsidian_account", None) if service is not None else None
        if account is not None and account.status().get("authenticated"):
            account.logout()

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        del ctx
        return BegunFlow(
            flow_id="credentials:obsidian",
            method="credentials",
            instructions="Sign in with your Obsidian account email and password.",
        )

    def exchange_flow(self, ctx: FlowExchangeContext) -> StoredCredentialBundle:
        from clio_agent.runtime.obsidian_client_runtime import ObsidianClientError  # noqa: PLC0415

        email = str(ctx.input_data.get("email") or "").strip()
        password = str(ctx.input_data.get("password") or "")
        mfa = str(ctx.input_data.get("mfa") or "").strip()
        if not email or not password:
            raise AuthError(
                "Email and password are required.",
                status_code=400,
                error_code="invalid_request",
            )
        account = self._account(ctx.app)
        try:
            account.login(email, password, mfa)
        except ObsidianClientError as exc:
            raise AuthError(
                str(exc),
                status_code=401,
                error_code=getattr(exc, "code", "sign_in_failed") or "sign_in_failed",
            ) from exc
        return StoredCredentialBundle(
            secret_key="obsidian/auth_token",
            payload={"authenticated": True},
            account_label=email,
        )

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        def _check() -> ProbeOutcome:
            try:
                account = self._account(ctx.app)
                vaults = account.vaults()
                return ProbeReady(
                    account_label="Obsidian Sync",
                    extra={"vault_count": len(vaults)},
                )
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                if "sign-in" in msg.lower() or "auth" in msg.lower():
                    return ProbeAuthRejected(msg)
                return ProbeFailed(msg)

        return await asyncio.to_thread(_check)


class S3CredentialsAdapter(AuthProviderAdapter):
    """Unified adapter for S3-compatible object storage credentials."""

    def __init__(self) -> None:
        self._spec = AuthAdapterSpec(
            domain="storage",
            provider_id="s3",
            display_name="Amazon S3 / S3-compatible",
            methods=("credentials",),
            secret_key_prefix="s3/",
            export_class="never",
            requires_data_access_guard=True,
            supports_sign_out=True,
            fields=(
                CredentialFieldSpec(
                    name="access_key_id", label="Access Key ID", field_type="text", required=True
                ),
                CredentialFieldSpec(
                    name="secret_access_key",
                    label="Secret Access Key",
                    field_type="password",
                    required=True,
                ),
                CredentialFieldSpec(
                    name="region",
                    label="Region",
                    field_type="text",
                    required=False,
                    placeholder="us-east-1",
                ),
                CredentialFieldSpec(
                    name="endpoint_url",
                    label="Endpoint URL",
                    field_type="text",
                    required=False,
                    placeholder="Optional custom S3 endpoint",
                ),
            ),
        )

    @property
    def spec(self) -> AuthAdapterSpec:
        return self._spec

    def _cred_id(self, key: AuthSubjectKey) -> str:
        return f"s3/{key.account_key or 'default'}"

    def load_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any
    ) -> StoredCredentialBundle | None:
        del app
        account = key.account_key or "default"
        try:
            cred = store.get("s3", account=account)
        except VaultError:
            return None
        if not isinstance(cred.secret, KeyPair) or not cred.secret.access_key_id:
            return None
        data = {
            "access_key_id": cred.secret.access_key_id,
            "secret_access_key": cred.secret.secret_access_key,
            "region": str(cred.secret.region or "us-east-1"),
            "endpoint_url": str(cred.secret.endpoint_url or ""),
        }
        return StoredCredentialBundle(
            secret_key=cred.id,
            payload=data,
            account_label=str(data.get("endpoint_url") or data.get("region") or "S3"),
        )

    def save_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        del app
        account = key.account_key or "default"
        store.put(
            Credential(
                id=self._cred_id(key),
                provider="s3",
                account=account,
                kind="s3_keys",
                secret=KeyPair(
                    access_key_id=str(bundle.payload.get("access_key_id") or ""),
                    secret_access_key=str(bundle.payload.get("secret_access_key") or ""),
                    region=str(bundle.payload.get("region") or "us-east-1") or None,
                    endpoint_url=str(bundle.payload.get("endpoint_url") or "") or None,
                ),
                upkeep=Upkeep.NOTHING,
                origin=SignedInOrigin(),
                updated_at=datetime.now(UTC),
            )
        )

    def delete_credential(self, key: AuthSubjectKey, store: Vault, app: Any) -> None:
        del app
        store.sign_out(self._cred_id(key))

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        return BegunFlow(
            flow_id=f"credentials:s3:{ctx.key.account_key}",
            method="credentials",
            instructions="Enter your S3 access key and secret access key.",
        )

    def exchange_flow(self, ctx: FlowExchangeContext) -> StoredCredentialBundle:
        access_key = str(ctx.input_data.get("access_key_id") or "").strip()
        secret_key = str(ctx.input_data.get("secret_access_key") or "").strip()
        if not access_key or not secret_key:
            raise AuthError(
                "Access Key ID and Secret Access Key are required.",
                status_code=400,
                error_code="invalid_request",
            )
        payload = {
            "access_key_id": access_key,
            "secret_access_key": secret_key,
            "region": str(ctx.input_data.get("region") or "us-east-1").strip(),
            "endpoint_url": str(ctx.input_data.get("endpoint_url") or "").strip(),
        }
        return StoredCredentialBundle(
            secret_key=self._cred_id(ctx.key),
            payload=payload,
            account_label=payload["endpoint_url"] or payload["region"] or "S3",
        )

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        if ctx.bundle is None or not ctx.bundle.payload.get("access_key_id"):
            return ProbeAuthRejected("No S3 credentials stored.")
        return ProbeReady(account_label=ctx.bundle.account_label)
