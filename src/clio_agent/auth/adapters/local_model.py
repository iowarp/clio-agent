"""Generic thin adapter for local/no-auth model providers (LM Studio, Ollama, llama.cpp)."""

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
    AuthSubjectKey,
    BegunFlow,
    ProbeOutcome,
    StoredCredentialBundle,
)
from clio_agent.providers.catalog_types import Provider
from clio_agent.secrets import SecretStore


class LocalModelAdapter(AuthProviderAdapter):
    """Adapter for local or no-auth providers that still participate in unified check/status."""

    def __init__(self, provider: Provider) -> None:
        self._provider = provider
        self._spec = AuthAdapterSpec(
            domain="model",
            provider_id=provider.id,
            display_name=provider.label,
            methods=("local",),
            secret_key_prefix="",
            export_class="never",
            dependent_targets=(provider.id,),
            requires_data_access_guard=False,
            supports_sign_out=False,
        )

    @property
    def spec(self) -> AuthAdapterSpec:
        return self._spec

    def load_credential(
        self, key: AuthSubjectKey, store: SecretStore, app: Any
    ) -> StoredCredentialBundle | None:
        del key, store, app
        return None

    def save_credential(
        self, key: AuthSubjectKey, store: SecretStore, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        del key, store, app, bundle

    def delete_credential(self, key: AuthSubjectKey, store: SecretStore, app: Any) -> None:
        del key, store, app

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        del ctx
        return BegunFlow(flow_id=f"local:{self._provider.id}", method="local")

    def exchange_flow(self, ctx: FlowExchangeContext) -> StoredCredentialBundle:
        del ctx
        return StoredCredentialBundle(secret_key="", payload={})

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        return await probe_model_targets(
            ctx.app,
            self._spec.dependent_targets,
            display_name=self._spec.display_name,
        )
