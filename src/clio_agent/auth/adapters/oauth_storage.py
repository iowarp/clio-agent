"""Generic thin adapter for OAuth data-source accounts (Globus, NDP, GitHub, Google Drive)."""

from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime, timedelta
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
from clio_agent.auth.types import (
    AuthAdapterSpec,
    AuthError,
    AuthSubjectKey,
    BegunFlow,
    DevicePending,
    ProbeAuthRejected,
    ProbeExpired,
    ProbeFailed,
    ProbeOutcome,
    ProbeReady,
    SignInMethod,
    StoredCredentialBundle,
)
from clio_agent.vault import SecretStoreBlockedError, SecretVaultLockedError, Vault


class OAuthStorageAdapter(AuthProviderAdapter):
    """One reusable adapter covering Globus, NDP, GitHub, and Google Drive accounts."""

    def __init__(
        self,
        *,
        provider_id: str,
        display_name: str,
        methods: tuple[SignInMethod, ...],
        dependent_targets: tuple[str, ...] = (),
    ) -> None:
        self._provider_id = provider_id
        self._spec = AuthAdapterSpec(
            domain="storage",
            provider_id=provider_id,
            display_name=display_name,
            methods=methods,
            secret_key_prefix=f"{provider_id}/",
            export_class="access_token_only",
            dependent_targets=dependent_targets,
            requires_data_access_guard=True,
            supports_sign_out=True,
            grant_provider_id=provider_id,
        )

    @property
    def spec(self) -> AuthAdapterSpec:
        return self._spec

    def _service(self, app: Any) -> Any:
        service = getattr(getattr(app, "state", None), "connected_storage", None)
        if service is None:
            raise AuthError(
                f"{self._spec.display_name} storage service is unavailable.",
                status_code=503,
                error_code="storage_unavailable",
            )
        return service

    def load_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any
    ) -> StoredCredentialBundle | None:
        canon = store.catalog.canonical_id(self._provider_id)
        cred: Credential | None = None
        try:
            for info in store.list(provider=canon):
                raw = store.store.get_entry_raw(info.id)
                if not raw:
                    continue
                candidate = Credential.model_validate_json(raw)
                if candidate.rejected_at is None:
                    cred = candidate
                    break
        except (VaultError, SecretStoreBlockedError, SecretVaultLockedError, ValueError):
            cred = None
        if cred is not None and isinstance(cred.secret, Bearer) and cred.secret.token:
            refresh_token = cred.renewal.refresh_token if cred.renewal is not None else ""
            return StoredCredentialBundle(
                secret_key=cred.id,
                payload={"provider": self._provider_id, "connected": True},
                access_token=cred.secret.token,
                refresh_token=refresh_token,
                expires_at=cred.expires_at.timestamp() if cred.expires_at is not None else None,
                account_label=self._spec.display_name,
            )

        service = getattr(getattr(app, "state", None), "connected_storage", None)
        if service is None:
            return None
        try:
            connected = bool(
                service.auth.account_connected(
                    service.principal, service.store.clio_id, self._provider_id
                )
            )
        except Exception:  # noqa: BLE001
            return None
        if not connected:
            return None
        try:
            rows = service.auth.grant_tokens(
                service.principal,
                service.store.clio_id,
                self._provider_id,
                refresh_within=0,
            )
        except Exception:  # noqa: BLE001
            rows = []
        access_token = str(rows[0].get("access_token") or "") if rows else ""
        entries = store.list(provider=self._provider_id)
        secret_key = (
            entries[0].id if entries else f"{self._provider_id}/{key.account_key or 'default'}"
        )
        return StoredCredentialBundle(
            secret_key=secret_key,
            payload={"provider": self._provider_id, "connected": True},
            access_token=access_token,
            grant_tokens=list(rows),
            account_label=self._spec.display_name,
        )

    def save_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        del app
        if not bundle.access_token or store.list(provider=self._provider_id):
            return
        account = key.account_key or "default"
        expires_dt = (
            datetime.fromtimestamp(bundle.expires_at, tz=UTC)
            if bundle.expires_at is not None
            else None
        )
        kind = "globus_transfer" if self._provider_id == "globus" else "oauth"
        renewal: Renewal | None = None
        upkeep = Upkeep.NOTHING
        if bundle.refresh_token:
            renewer = "globus_oauth" if self._provider_id == "globus" else "oauth_refresh"
            renewal = Renewal(
                refresh_token=bundle.refresh_token,
                token_endpoint=self._spec.endpoints.token_url,
                client_id=self._provider_id,
                renewer=renewer,
            )
            upkeep = Upkeep.ITSELF
        store.put(
            Credential(
                id=f"{self._provider_id}/{account}",
                provider=self._provider_id,
                account=account,
                kind=kind,
                secret=Bearer(token=bundle.access_token),
                expires_at=expires_dt,
                upkeep=upkeep,
                renewal=renewal,
                origin=SignedInOrigin(),
                updated_at=datetime.now(UTC),
            )
        )

    def delete_credential(self, key: AuthSubjectKey, store: Vault, app: Any) -> None:
        del key
        for info in list(store.list(provider=self._provider_id)):
            store.sign_out(info.id)
        service = getattr(getattr(app, "state", None), "connected_storage", None)
        if service is not None:
            service.auth.sign_out(service.principal, service.store.clio_id, self._provider_id)
            if self._provider_id == "github":
                service.github.clear()

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        service = self._service(ctx.app)
        record = service.auth.account_login(
            service.principal, service.store.clio_id, self._provider_id
        )
        desktop_redirect = str(ctx.redirect_uri or ctx.params.get("desktop_redirect") or "") or None
        local_browser = bool(ctx.params.get("local_browser", False))
        try:
            started = service.auth.start(
                record,
                desktop_redirect=desktop_redirect,
                local_browser=local_browser,
            )
        except Exception as exc:  # noqa: BLE001
            raise AuthError(str(exc), status_code=400, error_code="storage_sign_in_failed") from exc

        flow_id = str(started.get("flow_id") or secrets.token_urlsafe(16))
        if started.get("user_code"):
            return BegunFlow(
                flow_id=flow_id,
                method="device_code",
                user_code=str(started.get("user_code") or ""),
                verification_url=str(started.get("authorization_url") or ""),
                interval_s=float(started.get("interval") or 5.0),
                expires_in_s=float(started.get("expires_in") or 900.0),
                instructions=f"Enter the code to sign in to {self._spec.display_name}.",
                secret_state={"storage_flow_id": flow_id, "mode": "device"},
            )
        return BegunFlow(
            flow_id=flow_id,
            method="redirect_oauth",
            authorization_url=str(started.get("authorization_url") or ""),
            loopback=local_browser,
            expires_in_s=600.0,
            instructions=f"Continue in {self._spec.display_name} to connect your account.",
            secret_state={"storage_flow_id": flow_id, "mode": "redirect"},
        )

    def exchange_flow(self, ctx: FlowExchangeContext) -> StoredCredentialBundle | DevicePending:
        service = self._service(ctx.app)
        record = service.auth.account_login(
            service.principal, service.store.clio_id, self._provider_id
        )
        storage_flow_id = str(ctx.secret_state.get("storage_flow_id") or ctx.flow_id)
        callback_url = str(
            ctx.input_data.get("callback_url")
            or ctx.input_data.get("paste")
            or ctx.input_data.get("authorization_code")
            or ""
        ).strip()
        try:
            completed = bool(service.auth.complete(record, storage_flow_id, callback_url))
        except Exception as exc:  # noqa: BLE001
            raise AuthError(str(exc), status_code=401, error_code="storage_sign_in_failed") from exc

        if not completed:
            return DevicePending(interval_s=5.0)
        if self._provider_id == "github":
            service.github.clear()

        loaded = self.load_credential(ctx.key, ctx.store, ctx.app)
        if loaded is None:
            raise AuthError(
                f"{self._spec.display_name} sign-in did not save an account credential.",
                status_code=502,
                error_code="storage_sign_in_failed",
            )
        return loaded

    def refresh_credential(self, ctx: RefreshContext) -> StoredCredentialBundle | None:
        canon = ctx.store.catalog.canonical_id(self._provider_id)
        service = getattr(getattr(ctx.app, "state", None), "connected_storage", None)
        if service is not None:
            try:
                rows = service.auth.grant_tokens(
                    service.principal,
                    service.store.clio_id,
                    self._provider_id,
                    refresh_within=600.0,
                )
            except Exception as exc:  # noqa: BLE001
                raise AuthError(str(exc), status_code=401, error_code="credential_expired") from exc
            if rows:
                return self.load_credential(ctx.key, ctx.store, ctx.app)
        try:
            ctx.store.get(canon, min_life=timedelta(seconds=600))
        except VaultError as exc:
            raise AuthError(str(exc), status_code=401, error_code="credential_expired") from exc
        return self.load_credential(ctx.key, ctx.store, ctx.app)

    def revoke_remote(self, ctx: RevokeContext) -> None:
        # `forget_account` in delete_credential handles provider revocation via secrets/revocation.
        del ctx

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        service = getattr(getattr(ctx.app, "state", None), "connected_storage", None)
        if service is None:
            return ProbeFailed(f"{self._spec.display_name} storage service is unavailable.")

        def _verify() -> ProbeOutcome:
            try:
                connected = bool(
                    service.auth.account_connected(
                        service.principal, service.store.clio_id, self._provider_id
                    )
                )
                if not connected:
                    return ProbeExpired(
                        f"{self._spec.display_name} account is signed out or expired."
                    )
                rows = service.auth.grant_tokens(
                    service.principal,
                    service.store.clio_id,
                    self._provider_id,
                    refresh_within=(86400.0 * 365.0 if ctx.force_refresh else 60.0),
                )
                if not rows:
                    return ProbeExpired(
                        f"{self._spec.display_name} returned no active access token."
                    )
                return ProbeReady(
                    account_label=self._spec.display_name,
                    extra={"grant_token_count": len(rows)},
                )
            except PermissionError as exc:
                return ProbeAuthRejected(str(exc), revoked="revoked" in str(exc).lower())
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                low = msg.lower()
                if "revoked" in low:
                    return ProbeAuthRejected(msg, revoked=True)
                if (
                    "expired" in low
                    or "invalid_grant" in low
                    or "sign in again" in low
                    or "sign-in again" in low
                    or "authorization was rejected" in low
                    or "unauthorized" in low
                ):
                    return ProbeExpired(msg)
                return ProbeFailed(msg)

        return await asyncio.to_thread(_verify)
