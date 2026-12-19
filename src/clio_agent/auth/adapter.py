"""Thin provider adapter protocol — each provider supplies ONLY its own auth, endpoints, and probe."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from clio_agent.auth.types import (
    AuthAdapterSpec,
    AuthSubjectKey,
    BegunFlow,
    DevicePending,
    ProbeOutcome,
    StoredCredentialBundle,
)
from clio_agent.secrets import SecretStore


@dataclass(slots=True)
class FlowBeginContext:
    key: AuthSubjectKey
    store: SecretStore
    app: Any
    method: str | None = None
    redirect_uri: str | None = None
    force: bool = False
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class FlowExchangeContext:
    key: AuthSubjectKey
    store: SecretStore
    app: Any
    flow_id: str
    method: str
    secret_state: dict[str, Any]
    input_data: dict[str, Any]


@dataclass(slots=True)
class RefreshContext:
    key: AuthSubjectKey
    store: SecretStore
    app: Any
    bundle: StoredCredentialBundle


@dataclass(slots=True)
class RevokeContext:
    key: AuthSubjectKey
    store: SecretStore
    app: Any
    bundle: StoredCredentialBundle | None


@dataclass(slots=True)
class ProbeContext:
    key: AuthSubjectKey
    store: SecretStore
    app: Any
    bundle: StoredCredentialBundle | None
    force_refresh: bool = False


class AuthProviderAdapter:
    """Base contract every model, storage, Obsidian, and MCP provider implements."""

    @property
    def spec(self) -> AuthAdapterSpec:
        raise NotImplementedError

    def secret_key(self, key: AuthSubjectKey) -> str:
        """SecretStore key for ``key`` (preserves existing Credential Manager keys)."""
        prefix = self.spec.secret_key_prefix
        if not prefix:
            return ""
        if prefix.endswith("/"):
            return f"{prefix}{key.account_key}"
        return prefix

    def load_credential(
        self, key: AuthSubjectKey, store: SecretStore, app: Any
    ) -> StoredCredentialBundle | None:
        """Load the stored credential bundle (if any) from ``store``."""
        del key, store, app
        return None

    def save_credential(
        self, key: AuthSubjectKey, store: SecretStore, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        """Persist ``bundle`` into ``store`` with non-secret metadata."""
        del key, store, app, bundle

    def delete_credential(self, key: AuthSubjectKey, store: SecretStore, app: Any) -> None:
        """Delete stored credential(s) for ``key`` from ``store``."""
        del key, store, app

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        """Start an interactive sign-in flow; return secret state for PendingFlowStore."""
        raise NotImplementedError(f"{self.spec.display_name} does not support interactive sign-in")

    def exchange_flow(self, ctx: FlowExchangeContext) -> StoredCredentialBundle | DevicePending:
        """Complete or poll a sign-in flow; return credentials or DevicePending."""
        raise NotImplementedError(f"{self.spec.display_name} does not support flow exchange")

    def refresh_credential(self, ctx: RefreshContext) -> StoredCredentialBundle | None:
        """Refresh an expiring credential, or return None if refresh is unsupported."""
        del ctx
        return None

    def revoke_remote(self, ctx: RevokeContext) -> None:
        """Best-effort upstream token revocation on sign-out."""
        del ctx

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        """Verify live credentials and discover account identity / models / capabilities."""
        raise NotImplementedError
