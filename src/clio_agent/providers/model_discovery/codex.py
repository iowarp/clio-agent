"""Codex Direct model discovery: the backend's LIVE account model list.

The Direct transport's models come from the Codex backend itself
(:func:`clio_agent.providers.codex.model_list.fetch_direct_models`, the same
``GET /backend-api/codex/models`` the official Codex CLI reads), asked with
CLIO's own Codex credential. There is no compiled-in or maintained model list
behind it: a model the account cannot use never appears, and a new model
appears as soon as the backend lists it for the Codex version CLIO ships.

Each row carries only what the backend reported (id, name, context window,
input modalities, reasoning efforts). Historical PDF canaries on other models
do not establish native PDF preparation for every model or current backend.
The output-token limit is not reported by the list and stays unknown.

The result is recorded by the refresh overlay (the ONE model-catalog cache:
TTL, kept last-good list, typed staleness), exactly like every other provider's
discovered list.
"""

from __future__ import annotations

from typing import Any

from clio_agent.providers.codex.credentials import CodexCredentialStore, direct_signed_in
from clio_agent.providers.codex.errors import (
    CODEX_AUTHENTICATION_ERROR_MESSAGE,
    CODEX_LOGIN_EXPIRED_MESSAGE,
)
from clio_agent.providers.codex.model_list import (
    CodexModelListError,
    DirectModel,
    fetch_direct_models,
)
from clio_agent.providers.model_discovery.modality_evidence import modality_evidence
from clio_agent.providers.model_discovery.overlay import (
    CODEX_SOURCE,
    ProviderDiscoveryResult,
    read_overlay,
)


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
        # Not reported by the backend's model list: a confirmed unknown, never
        # a value from a community catalog guessing at this model id.
        "output_limit": None,
        "context_source": CODEX_SOURCE,
        **_capability_row(model),
        # The field names the codex thinking dialect reads.
        "supported_reasoning_efforts": list(model.reasoning_efforts),
        "default_reasoning_effort": model.default_reasoning_effort,
    }


def discover_codex(
    *, credential_store: CodexCredentialStore | None = None
) -> ProviderDiscoveryResult:
    """Ask the Codex backend for this account's Direct-transport models.

    Args:
        credential_store: Injection seam for tests.

    Returns:
        A result whose ``failed_reason`` is a typed
        :data:`~clio_agent.providers.codex.model_list.DIRECT_MODEL_LIST_REASONS`
        code (or the shared sign-in message when no credential is stored).
    """

    store = credential_store or CodexCredentialStore()
    if not direct_signed_in(store):
        return ProviderDiscoveryResult(
            provider="codex",
            discovered=[],
            source=CODEX_SOURCE,
            failed_reason=CODEX_AUTHENTICATION_ERROR_MESSAGE,
        )
    try:
        listing = fetch_direct_models(store=store)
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


def codex_login_refused() -> str:
    """Return what to run when the last Codex refresh was refused for its login, else ``""``.

    A refused login leaves no models to serve and outranks a kept older list, so the
    catalog says how to sign in again instead of "not validated". Propagates
    :class:`~clio_agent.providers.model_discovery.overlay.OverlayMalformedError`.
    """

    entry = read_overlay().get("codex")
    return codex_refusal(str(entry.get("failed_reason") or "") if isinstance(entry, dict) else "")


def codex_refusal(failed_reason: str) -> str:
    """Return what to run when ``failed_reason`` is a refused Codex login, else ``""``."""

    if failed_reason.startswith("codex_direct_auth_rejected:"):
        return CODEX_LOGIN_EXPIRED_MESSAGE
    return ""


def codex_sign_in_problem() -> str:
    """Return what to run before Codex can be used, or ``""`` when its sign-in is good.

    Propagates :class:`~clio_agent.providers.model_discovery.overlay.OverlayMalformedError`
    for a signed-in Codex whose refresh record cannot be read.
    """

    if not direct_signed_in():
        return CODEX_AUTHENTICATION_ERROR_MESSAGE
    return codex_login_refused()


__all__ = [
    "codex_login_refused",
    "codex_refusal",
    "codex_sign_in_problem",
    "discover_codex",
]
