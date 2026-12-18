"""Generic thin adapter for OAuth data-source accounts (Globus, NDP, GitHub, Google Drive)."""

from __future__ import annotations

import asyncio
import secrets
from typing import Any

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
from clio_agent.secrets import SecretStore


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
            secret_key_prefix=f"storage-oauth/{provider_id}/",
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
        self, key: AuthSubjectKey, store: SecretStore, app: Any
    ) -> StoredCredentialBundle | None:
        del key, store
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
        # Discover exact scope key in SecretStore for credential location badge.
        meta_keys = list(
            service.auth.secret_store().list_metadata(f"storage-oauth/{self._provider_id}/").keys()
        )
        secret_key = meta_keys[0] if meta_keys else f"storage-oauth/{self._provider_id}/default"
        return StoredCredentialBundle(
            secret_key=secret_key,
            payload={"provider": self._provider_id, "connected": True},
            access_token=access_token,
            grant_tokens=list(rows),
            account_label=self._spec.display_name,
        )

    def save_credential(
        self, key: AuthSubjectKey, store: SecretStore, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        # StorageAuth already persists atomically under storage-oauth/<provider>/account_<id>.
        del key, store, app, bundle

    def delete_credential(self, key: AuthSubjectKey, store: SecretStore, app: Any) -> None:
        del key, store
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
        service = getattr(getattr(ctx.app, "state", None), "connected_storage", None)
        if service is None:
            return None
        try:
            rows = service.auth.grant_tokens(
                service.principal,
                service.store.clio_id,
                self._provider_id,
                refresh_within=600.0,
            )
        except Exception as exc:  # noqa: BLE001
            raise AuthError(str(exc), status_code=401, error_code="credential_expired") from exc
        if not rows:
            return None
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
