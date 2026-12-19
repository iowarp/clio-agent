"""Codex model discovery: the account's live model list from ``GET /v1/models``.

Models come from :func:`clio_agent.providers.codex.model_list.fetch_direct_models`
(``GET https://api.openai.com/v1/models``) authenticated via the token vault.
There is no compiled-in or maintained model list behind it: a model the account
cannot use never appears.

Each row carries only what the API reported (id, name, context window,
input modalities, reasoning efforts). The output-token limit is not reported by
the list and stays unknown.

The result is recorded by the refresh overlay (the ONE model-catalog cache:
TTL, kept last-good list, typed staleness), exactly like every other provider's
discovered list.
"""

from __future__ import annotations

from typing import Any

from clio_agent.providers.codex.errors import CODEX_AUTHENTICATION_ERROR_MESSAGE
from clio_agent.providers.codex.model_list import (
    CodexModelListError,
    DirectModel,
    fetch_direct_models,
)
from clio_agent.providers.codex.oauth import direct_signed_in
from clio_agent.providers.model_discovery.modality_evidence import modality_evidence
from clio_agent.providers.model_discovery.overlay import CODEX_SOURCE, ProviderDiscoveryResult


def _capability_row(model: DirectModel) -> dict[str, Any]:
    reported = list(model.input_modalities)
    if not reported:
        return {
            "capabilities": [],
            "capability_evidence": modality_evidence(
                source="codex_direct_model_list",
                reason="modality_unreported",
                unevidenced=("image", "pdf"),
            ),
        }
    return {
        "capabilities": reported,
        "capability_evidence": modality_evidence(
            source="codex_direct_model_list", reason="modality_reported"
        ),
    }


def _discovered_row(model: DirectModel) -> dict[str, Any]:
    return {
        "id": model.id,
        "name": model.name,
        "description": model.description,
        "context_window": model.context_window,
        "output_limit": None,
        "context_source": CODEX_SOURCE,
        **_capability_row(model),
        "supported_reasoning_efforts": list(model.reasoning_efforts),
        "default_reasoning_effort": model.default_reasoning_effort,
    }


def discover_codex() -> ProviderDiscoveryResult:
    """Query OpenAI for this account's picker-visible Codex models."""
    if not direct_signed_in():
        return ProviderDiscoveryResult(
            provider="codex",
            discovered=[],
            source=CODEX_SOURCE,
            failed_reason=CODEX_AUTHENTICATION_ERROR_MESSAGE,
        )
    try:
        listing = fetch_direct_models()
    except CodexModelListError as exc:
        return ProviderDiscoveryResult(
            provider="codex", discovered=[], source=CODEX_SOURCE, failed_reason=str(exc)
        )
    return ProviderDiscoveryResult(
        provider="codex",
        discovered=[_discovered_row(model) for model in listing.models],
        source=CODEX_SOURCE,
        default_model=listing.default_model,
    )


__all__ = ["discover_codex"]
