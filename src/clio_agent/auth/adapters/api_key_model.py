"""Generic thin adapter for every API-key cloud model provider (OpenAI, Anthropic, OpenRouter, ...)."""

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
    CredentialFieldSpec,
    ProbeOutcome,
    StoredCredentialBundle,
)
from clio_agent.providers.api_key_store import ProviderApiKeyStore
from clio_agent.providers.catalog_types import Provider
from clio_agent.providers.model_discovery import resolve_cloud_api_key
from clio_agent.secrets import SecretStore


class ApiKeyModelAdapter(AuthProviderAdapter):
    """One reusable adapter covering every ``requires_api_key`` model provider."""

    def __init__(self, provider: Provider) -> None:
        self._provider = provider
        self._secret_key = f"provider-key/{provider.id}"
        self._spec = AuthAdapterSpec(
            domain="model",
            provider_id=provider.id,
            display_name=provider.label,
            methods=("api_key",),
            secret_key_prefix=self._secret_key,
            export_class="never",
            dependent_targets=(provider.id,),
            requires_data_access_guard=False,
            supports_sign_out=True,
            fields=(
                CredentialFieldSpec(
                    name="api_key",
                    label=f"{provider.label} API key",
                    field_type="password",
                    required=True,
                    placeholder=provider.api_key_env or "sk-...",
                ),
            ),
        )

    @property
    def spec(self) -> AuthAdapterSpec:
        return self._spec

    def load_credential(
        self, key: AuthSubjectKey, store: SecretStore, app: Any
    ) -> StoredCredentialBundle | None:
        del key, app
        saved = store.get_secret(self._secret_key)
        if saved:
            return StoredCredentialBundle(
                secret_key=self._secret_key,
                payload={"api_key": saved},
                access_token=saved,
                account_label="Saved API key",
            )
        env_key = resolve_cloud_api_key(self._provider.id)
        if env_key:
            return StoredCredentialBundle(
                secret_key=self._secret_key,
                payload={"api_key_source": "env"},
                account_label=f"Environment ({self._provider.api_key_env or 'API key'})",
            )
        return None

    def save_credential(
        self, key: AuthSubjectKey, store: SecretStore, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        del key, store, app
        api_key = str(bundle.payload.get("api_key") or bundle.access_token or "").strip()
        ProviderApiKeyStore().save(self._provider.id, api_key)

    def delete_credential(self, key: AuthSubjectKey, store: SecretStore, app: Any) -> None:
        del key, store, app
        ProviderApiKeyStore().clear(self._provider.id)

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        del ctx
        return BegunFlow(
            flow_id=f"apikey:{self._provider.id}",
            method="api_key",
            instructions=f"Enter your {self._provider.label} API key.",
        )

    def exchange_flow(self, ctx: FlowExchangeContext) -> StoredCredentialBundle:
        api_key = str(
            ctx.input_data.get("api_key")
            or ctx.input_data.get("key")
            or ctx.input_data.get("paste")
            or ""
        ).strip()
        if not api_key:
            raise AuthError(
                f"{self._provider.label} API key is required.",
                status_code=400,
                error_code="invalid_request",
            )
        return StoredCredentialBundle(
            secret_key=self._secret_key,
            payload={"api_key": api_key},
            access_token=api_key,
            account_label="Saved API key",
        )

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        return await probe_model_targets(
            ctx.app,
            self._spec.dependent_targets,
            display_name=self._spec.display_name,
        )
