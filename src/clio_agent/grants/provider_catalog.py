"""Declarative ``ProviderAuthSpec`` catalog (data, not per-provider if/else).

Every provider difference — fulfillment mode, allowed Issuer locations, holder
limits, default/max TTLs, mint coalescing, resource prefixes, SecretStore key
prefix, and disallow reason — lives here as ``ProviderAuthSpec`` data.
"""

from __future__ import annotations

from collections.abc import Iterable

from clio_schemas.grants import IssuerLocation, ProviderAuthSpec

from clio_agent.grants.errors import GrantError

__all__ = [
    "DEFAULT_PROVIDER_SPECS",
    "ProviderCatalog",
    "default_provider_catalog",
]

_ALL_LOCATIONS: list[IssuerLocation] = ["in_process_local", "laptop_relay", "org_hub"]
_PERSONAL_LOCATIONS: list[IssuerLocation] = ["in_process_local", "laptop_relay"]
_LOCAL_ONLY: list[IssuerLocation] = ["in_process_local"]

# Declarative preset aliases -> canonical grant provider_id.
_PROVIDER_ALIASES: dict[str, str] = {
    "argonne_sophia": "argonne",
    "argonne_metis": "argonne",
    "argonne_polaris": "argonne",
    "argonne_aurora": "argonne",
    "alcf": "argonne",
    "alcf_sophia": "argonne",
    "alcf_metis": "argonne",
}


def _llm_api_spec(provider_id: str, display_name: str) -> ProviderAuthSpec:
    return ProviderAuthSpec(
        provider_id=provider_id,
        display_name=display_name,
        mode="gateway_proxy",
        allowed_issuer_locations=list(_ALL_LOCATIONS),
        max_holders=None,
        default_ttl_s=3600,
        max_ttl_s=3600,
        mint_coalescing="none",
        resource_prefixes=[f"model:{provider_id}", "model:"],
        secret_store_prefix=f"provider-key/{provider_id}",
    )


DEFAULT_PROVIDER_SPECS: tuple[ProviderAuthSpec, ...] = (
    # Storage & data OAuth / delegated token providers (§8.2).
    ProviderAuthSpec(
        provider_id="globus",
        display_name="Globus",
        mode="delegated_token",
        allowed_issuer_locations=list(_ALL_LOCATIONS),
        max_holders=None,
        default_ttl_s=3600,
        max_ttl_s=86400,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["globus:"],
        secret_store_prefix="storage-oauth/globus/",
    ),
    ProviderAuthSpec(
        provider_id="github",
        display_name="GitHub",
        mode="delegated_token",
        allowed_issuer_locations=list(_ALL_LOCATIONS),
        max_holders=None,
        default_ttl_s=7200,
        max_ttl_s=28800,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["github:"],
        secret_store_prefix="storage-oauth/github/",
    ),
    ProviderAuthSpec(
        provider_id="google_drive",
        display_name="Google Drive",
        mode="delegated_token",
        allowed_issuer_locations=list(_ALL_LOCATIONS),
        max_holders=None,
        default_ttl_s=3600,
        max_ttl_s=3600,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["gdrive:", "google_drive:"],
        secret_store_prefix="storage-oauth/google_drive/",
    ),
    ProviderAuthSpec(
        provider_id="s3",
        display_name="S3 Object Storage",
        mode="delegated_token",
        allowed_issuer_locations=list(_ALL_LOCATIONS),
        max_holders=None,
        default_ttl_s=900,
        max_ttl_s=3600,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["s3:"],
        secret_store_prefix="storage-s3/",
    ),
    ProviderAuthSpec(
        provider_id="sftp",
        display_name="SFTP",
        mode="personal_single_holder",
        allowed_issuer_locations=list(_LOCAL_ONLY),
        max_holders=1,
        default_ttl_s=3600,
        max_ttl_s=3600,
        mint_coalescing="none",
        resource_prefixes=["sftp:"],
        secret_store_prefix="storage-sftp/",
    ),
    ProviderAuthSpec(
        provider_id="ndp",
        display_name="National Data Platform",
        mode="delegated_token",
        allowed_issuer_locations=list(_ALL_LOCATIONS),
        max_holders=None,
        default_ttl_s=3600,
        max_ttl_s=3600,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["ndp:"],
        secret_store_prefix="storage-oauth/ndp/",
    ),
    ProviderAuthSpec(
        provider_id="box",
        display_name="Box",
        mode="delegated_token",
        allowed_issuer_locations=list(_ALL_LOCATIONS),
        max_holders=None,
        default_ttl_s=3600,
        max_ttl_s=3600,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["box:"],
        secret_store_prefix="storage-oauth/box/",
    ),
    ProviderAuthSpec(
        provider_id="dropbox",
        display_name="Dropbox",
        mode="delegated_token",
        allowed_issuer_locations=list(_ALL_LOCATIONS),
        max_holders=None,
        default_ttl_s=3600,
        max_ttl_s=3600,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["dropbox:"],
        secret_store_prefix="storage-oauth/dropbox/",
    ),
    ProviderAuthSpec(
        provider_id="onedrive",
        display_name="OneDrive",
        mode="delegated_token",
        allowed_issuer_locations=list(_ALL_LOCATIONS),
        max_holders=None,
        default_ttl_s=3600,
        max_ttl_s=3600,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["onedrive:"],
        secret_store_prefix="storage-oauth/onedrive/",
    ),
    ProviderAuthSpec(
        provider_id="obsidian",
        display_name="Obsidian Sync",
        mode="personal_single_holder",
        allowed_issuer_locations=list(_LOCAL_ONLY),
        max_holders=1,
        default_ttl_s=3600,
        max_ttl_s=3600,
        mint_coalescing="none",
        resource_prefixes=["obsidian:"],
        secret_store_prefix="storage-oauth/obsidian/",
    ),
    # Model & inference providers.
    ProviderAuthSpec(
        provider_id="argonne",
        display_name="Argonne ALCF Inference",
        mode="delegated_token",
        allowed_issuer_locations=list(_ALL_LOCATIONS),
        max_holders=None,
        default_ttl_s=3600,
        max_ttl_s=86400,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["model:argonne", "argonne:"],
        secret_store_prefix="provider-oauth/argonne/default",
    ),
    ProviderAuthSpec(
        provider_id="copilot",
        display_name="GitHub Copilot",
        mode="personal_single_holder",
        allowed_issuer_locations=list(_PERSONAL_LOCATIONS),
        max_holders=1,
        default_ttl_s=1800,
        max_ttl_s=1800,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["model:copilot", "copilot:"],
        secret_store_prefix="storage-oauth/github/",
    ),
    ProviderAuthSpec(
        provider_id="codex",
        display_name="OpenAI Codex",
        mode="personal_single_holder",
        allowed_issuer_locations=list(_PERSONAL_LOCATIONS),
        max_holders=1,
        default_ttl_s=1800,
        max_ttl_s=3600,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["model:codex", "codex:"],
        secret_store_prefix="provider-oauth/codex/default",
    ),
    ProviderAuthSpec(
        provider_id="claude_code",
        display_name="Claude Code",
        mode="personal_single_holder",
        allowed_issuer_locations=list(_PERSONAL_LOCATIONS),
        max_holders=1,
        default_ttl_s=1800,
        max_ttl_s=3600,
        mint_coalescing="none",
        resource_prefixes=["model:claude_code", "claude_code:"],
        secret_store_prefix="provider-oauth/claude_code/",
    ),
    ProviderAuthSpec(
        provider_id="mcp",
        display_name="MCP OAuth",
        mode="delegated_token",
        allowed_issuer_locations=list(_ALL_LOCATIONS),
        max_holders=None,
        default_ttl_s=3600,
        max_ttl_s=3600,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["mcp:"],
        secret_store_prefix="mcp-oauth/",
    ),
    # Generic and named LLM API-key providers (gateway_proxy).
    _llm_api_spec("llm_api", "LLM API Gateway"),
    _llm_api_spec("openai", "OpenAI API"),
    _llm_api_spec("anthropic", "Anthropic API"),
    _llm_api_spec("openrouter", "OpenRouter API"),
    _llm_api_spec("gemini", "Google Gemini API"),
    _llm_api_spec("deepseek", "DeepSeek API"),
    _llm_api_spec("xai", "xAI API"),
    _llm_api_spec("mistral", "Mistral API"),
    _llm_api_spec("groq", "Groq API"),
    _llm_api_spec("ollama", "Ollama"),
    _llm_api_spec("lmstudio", "LM Studio"),
    _llm_api_spec("vllm", "vLLM"),
    _llm_api_spec("custom", "Custom OpenAI-Compatible API"),
    # Ephemeral run-scoped service account placeholder (org_hub slot only).
    ProviderAuthSpec(
        provider_id="ephemeral_run_service",
        display_name="Ephemeral Run Service Account",
        mode="ephemeral_run_service",
        allowed_issuer_locations=["org_hub"],
        max_holders=None,
        default_ttl_s=3600,
        max_ttl_s=86400,
        mint_coalescing="per_grant_scope",
        resource_prefixes=["run:"],
        secret_store_prefix="",
    ),
)


class ProviderCatalog:
    """Lookup table of declarative :class:`ProviderAuthSpec` entries."""

    def __init__(self, specs: Iterable[ProviderAuthSpec] = DEFAULT_PROVIDER_SPECS) -> None:
        self._specs: dict[str, ProviderAuthSpec] = {}
        for spec in specs:
            self._specs[spec.provider_id.lower()] = spec

    def canonical_id(self, provider_id: str) -> str:
        """Normalize a provider or preset ID to its canonical grant catalog ID."""
        key = provider_id.strip().lower()
        return _PROVIDER_ALIASES.get(key, key)

    def get(self, provider_id: str) -> ProviderAuthSpec:
        """Return the spec for ``provider_id``, or fail closed with ``provider_not_supported``."""
        key = self.canonical_id(provider_id)
        spec = self._specs.get(key)
        if spec is None:
            raise GrantError(
                "provider_not_supported",
                f"Provider '{provider_id}' is not registered in the grant catalog.",
                detail={"provider_id": provider_id},
            )
        return spec

    def register(self, spec: ProviderAuthSpec) -> None:
        """Register or replace a provider spec in this catalog instance."""
        self._specs[spec.provider_id.lower()] = spec

    def list_specs(self) -> list[ProviderAuthSpec]:
        """Return all registered provider specs sorted by ``provider_id``."""
        return [self._specs[k] for k in sorted(self._specs)]

    def has(self, provider_id: str) -> bool:
        """Return True if ``provider_id`` is registered."""
        return self.canonical_id(provider_id) in self._specs

    def resolve_for_resource(
        self,
        resource: str,
        *,
        provider_id: str | None = None,
    ) -> ProviderAuthSpec:
        """Resolve the :class:`ProviderAuthSpec` from explicit ``provider_id`` or resource prefix."""
        if provider_id:
            return self.get(provider_id)
        lower = resource.strip().lower()
        # Longest prefix match so model:argonne beats model:.
        best: tuple[int, ProviderAuthSpec] | None = None
        for spec in self._specs.values():
            for prefix in spec.resource_prefixes:
                norm_prefix = prefix.lower()
                if lower.startswith(norm_prefix):
                    if best is None or len(norm_prefix) > best[0]:
                        best = (len(norm_prefix), spec)
        if best is not None:
            return best[1]
        raise GrantError(
            "provider_not_supported",
            f"No provider in the grant catalog matches resource '{resource}'.",
            detail={"resource": resource},
        )


_DEFAULT_CATALOG = ProviderCatalog()


def default_provider_catalog() -> ProviderCatalog:
    """Return the process-wide default declarative provider catalog."""
    return _DEFAULT_CATALOG
