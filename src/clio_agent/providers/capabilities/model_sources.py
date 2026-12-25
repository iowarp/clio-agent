"""Model-record source precedence (brief 5.1).

A :class:`~clio_agent.providers.capabilities.records.ModelCapabilities` is
assembled from up to five layers, tried in this fixed order, PER FIELD (a
higher layer that leaves a field unknown does not block a lower layer from
filling it):

1. **user** -- an explicit override from the settings panel.
2. **overlay** -- the manual model overlay (brief Part 8):
   :class:`~clio_agent.providers.capabilities.model_overlay.CatalogOverlaySource`,
   consulted by default so this precedence chain and its call sites never had
   to change once P6 landed.
3. **server_report** -- what the handshake adapter itself evidenced (Ollama
   ``capabilities``, LM Studio ``trained_for_tool_use``, ...). Built by the
   adapter, passed in.
4. **hf_repo** -- the Hugging Face repo layer (brief 6.1: recommended sampling,
   a chat-template scan for thinking/tools). Fetching it is P4b;
   :class:`HfRepoSource` is the interface point.
5. **community catalogs** -- models.dev, the LiteLLM community map, and (not
   yet wired -- no fetcher exists for it in this codebase) OpenRouter's
   model-level fields. Reuses
   :mod:`clio_agent.providers.handshake.sources` (models.dev / litellm / the
   local DB) rather than fetching anything a second time.

Never left unresolved: a field nothing establishes becomes an honest
``unknown()`` :class:`~clio_agent.providers.capabilities.records.Fact`, not a
bare ``None`` sitting outside the type.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Protocol, cast

from clio_agent.providers.capabilities.model_facts import ParameterCount
from clio_agent.providers.capabilities.records import (
    Fact,
    FactSource,
    ModelCapabilities,
    task_fact,
    unknown,
)

logger = logging.getLogger(__name__)

#: The field names merged, in the exact order :class:`ModelCapabilities` (and
#: therefore :func:`merge_model_layers`) declares them.
_FACT_FIELDS: tuple[str, ...] = (
    "task",
    "context_max",
    "output_max",
    "input_modalities",
    "output_modalities",
    "domains",
    "tools",
    "parallel_tool_calls",
    "structured_output",
    "thinking",
    "forbidden_params",
    "sampling_thinking",
    "sampling_instruct",
    "description",
    "released_at",
    "parameters",
    "catalog_pricing",
    "hf_repo",
    "stream_shape",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class OverlaySource(Protocol):
    """A source of model-overlay facts (brief Part 8), keyed by model key."""

    def facts(self, model_key: str) -> ModelCapabilities | None:
        """Return this model's overlay-recorded facts, or ``None`` for no entry."""
        ...


class HfRepoSource(Protocol):
    """A source of Hugging Face repo facts (brief 6.1), keyed by model key.

    Fetching real Hugging Face data (``generation_config.json``, a chat-template
    scan) is P4b. No implementation is wired in this slice; a caller that has
    none simply omits ``hf_repo`` from :func:`resolve_model_capabilities`.
    """

    def facts(self, model_key: str) -> ModelCapabilities | None:
        """Return this model's Hugging Face-derived facts, or ``None``."""
        ...


def community_catalog_facts(model_id: str, *, allow_fetch: bool = True) -> ModelCapabilities | None:
    """Model facts from the fetched community catalogs (brief 5.1 step 5).

    Reuses :mod:`clio_agent.providers.handshake.sources` rather than fetching
    anything a second time:

    * ``context_max``/``output_max`` -- models.dev -> the LiteLLM community map
      -> the local DB (:func:`~clio_agent.providers.handshake.sources.resolve_context`
      and ``resolve_output_limit``);
    * ``input_modalities`` -- models.dev ``modalities.input``, else LiteLLM's
      ``supports_vision``/``supports_audio_input``/``supports_pdf_input``
      (:func:`~clio_agent.providers.handshake.sources.resolve_input_modalities`);
    * ``task`` -- LiteLLM ``mode``, else a models.dev output list that
      lacks text (:func:`~clio_agent.providers.handshake.sources.resolve_task`).

    Every id goes through the sources' shared normalization
    (:mod:`~clio_agent.providers.handshake.sources._normalize`), so an
    org-prefixed wire id such as ``google/gemma-4-31B-it`` matches the catalog's
    own key. OpenRouter's model-level catalog fields are the fifth named source
    (brief 5.1) but no fetcher for it exists in this codebase yet (OpenRouter's
    per-route fields read live in the handshake are DEPLOYMENT facts, not this
    tier), so this only ever returns the models.dev/litellm/db tiers.

    Returns ``None`` when the id resolves through no catalog at all; otherwise
    every field on the returned record carries its own known/unknown status --
    a catalog that states no modalities leaves ``input_modalities`` UNKNOWN,
    never "text only".
    """

    from clio_agent.providers.handshake import sources  # noqa: PLC0415

    if not (model_id or "").strip():
        return None
    from clio_agent.providers.capabilities.catalog_facts import (  # noqa: PLC0415
        descriptive_catalog_facts,
    )

    limits = _catalog_limit_facts(model_id, sources, allow_fetch=allow_fetch)
    descriptive = descriptive_catalog_facts(model_id, allow_fetch=allow_fetch)
    if limits is None and descriptive is None:
        return None
    return merge_model_layers(model_id, limits, descriptive)


def _catalog_limit_facts(
    model_id: str, sources: Any, *, allow_fetch: bool = True
) -> ModelCapabilities | None:
    """Limits, modalities and task from models.dev / LiteLLM / the local DB."""
    observed_at = _now_iso()
    context, context_source = sources.resolve_context(model_id, "", allow_fetch=allow_fetch)
    output = sources.resolve_output_limit(model_id, "", allow_fetch=allow_fetch)
    modalities, modality_source, modality_detail = sources.resolve_input_modalities(
        model_id, allow_fetch=allow_fetch
    )
    task, type_source, type_detail = sources.resolve_task(model_id, allow_fetch=allow_fetch)
    if context is None and output is None and modalities is None and task is None:
        return None
    # resolve_context's provenance strings are exactly "models.dev" | "litellm" | "db"
    # (or "" on a miss) -- all valid FactSource members already.
    context_fact = (
        Fact(value=context, source=cast(FactSource, context_source), observed_at=observed_at)
        if context is not None and context_source
        else unknown()
    )
    # resolve_output_limit does not report which tier answered; models.dev is
    # tried first inside it, so that is the honest label for a hit here.
    output_fact = (
        Fact(value=output, source="models.dev", observed_at=observed_at)
        if output is not None
        else unknown()
    )
    modality_fact = (
        Fact(
            value=modalities,
            source=cast(FactSource, modality_source),
            observed_at=observed_at,
            detail=modality_detail,
        )
        if modalities is not None
        else unknown("no community catalog states this model's input modalities")
    )
    type_fact = task_fact(
        task,
        source=cast(FactSource, type_source or "unknown"),
        observed_at=observed_at,
        detail=type_detail or "no community catalog states this model's task",
    )
    return ModelCapabilities(
        model_key=model_id,
        task=type_fact,
        context_max=context_fact,
        output_max=output_fact,
        input_modalities=modality_fact,
    )


def merge_model_layers(model_key: str, *layers: ModelCapabilities | None) -> ModelCapabilities:
    """Merge model-capability layers field-by-field, highest precedence first.

    Args:
        model_key: The canonical key the merged record is stamped with
            (independent of which layer produced which field).
        *layers: Layers in precedence order (index 0 wins ties). ``None`` marks
            an absent layer (e.g. no overlay entry, no HF repo identified) and
            is skipped.

    Returns:
        One :class:`ModelCapabilities` whose every field is the first KNOWN
        fact found across ``layers``, or an honest ``unknown()`` fact when no
        layer establishes it at all.
    """

    resolved: dict[str, Fact] = {}
    for field_name in _FACT_FIELDS:
        chosen: Fact | None = None
        for layer in layers:
            if layer is None:
                continue
            candidate = getattr(layer, field_name)
            if isinstance(candidate, Fact) and candidate.known:
                chosen = candidate
                break
        resolved[field_name] = chosen if chosen is not None else unknown()
    return ModelCapabilities(model_key=model_key, **resolved)


def resolve_model_capabilities(
    model_key: str,
    *,
    user_override: ModelCapabilities | None = None,
    overlay: OverlaySource | None = None,
    server_report: ModelCapabilities | None = None,
    hf_repo: HfRepoSource | None = None,
    community_lookup_id: str | None = None,
    authoritative_report: bool = False,
    allow_network_fetch: bool = True,
) -> ModelCapabilities:
    """Resolve one model's effective facts through the full brief 5.1 precedence.

    Args:
        model_key: The canonical model key the result is stamped with.
        user_override: An explicit settings-panel override, highest precedence.
        overlay: The overlay source to consult; defaults to the real
            :func:`~clio_agent.providers.capabilities.model_overlay.default_overlay_source`
            (brief Part 8/P6). Callers inject a fake for tests.
        server_report: The facts the live handshake adapter evidenced this run.
        hf_repo: The Hugging Face repo source to consult, when one is wired
            (P4b); omitted entirely when the caller has none.
        authoritative_report: The server report comes from a provider whose
            own catalog is the model's source of truth (OpenRouter's
            ``/api/v1/models``, see ``handshake.base._AUTHORITATIVE_DIALECTS``):
            it then ranks directly below a user override, above the overlay.
        community_lookup_id: The wire/catalog id to resolve through
            :func:`community_catalog_facts`, when different from ``model_key``
            (e.g. before a link is established). Defaults to ``model_key``.
        allow_network_fetch: When ``False``, community catalog lookups read
            disk caches / packaged backups only without blocking on cold
            internet downloads.

    Returns:
        The merged :class:`ModelCapabilities`, per-field precedence-resolved.
    """

    if overlay is not None:
        overlay_source = overlay
    else:
        from clio_agent.providers.capabilities.model_overlay import (  # noqa: PLC0415
            default_overlay_source,
        )

        overlay_source = default_overlay_source()
    overlay_facts = overlay_source.facts(model_key)
    catalog_facts = community_catalog_facts(
        community_lookup_id or model_key, allow_fetch=allow_network_fetch
    )
    if hf_repo is None:
        hf_repo = _linked_hf_source(user_override, server_report, overlay_facts, catalog_facts)
    hf_facts = hf_repo.facts(model_key) if hf_repo is not None else None
    if authoritative_report:
        top = (user_override, server_report, overlay_facts)
    else:
        top = (user_override, overlay_facts, server_report)
    merged = merge_model_layers(model_key, *top, hf_facts, catalog_facts)
    merged = replace(merged, parameters=model_parameter_count(merged.parameters, hf_facts))
    # A release date: a curated catalog's release_date outranks the Hub repo's
    # createdAt (a repo can be created, or re-uploaded, apart from the release).
    released = merge_model_layers(model_key, *top, catalog_facts, hf_facts).released_at
    return replace(merged, released_at=released)


def model_parameter_count(chosen: Fact, hf_facts: ModelCapabilities | None) -> Fact:
    """The model's own parameter count, keeping a converted file's count as evidence.

    A ``scope="file"`` count (weights stored in one GGUF) yields to the Hub
    checkpoint's count of the model itself. The file's number is not
    overridden, it is reported beside the model's in the detail, with the
    exact reason for the difference when the file states it (a tied embedding
    matrix stored a second time is ``n_vocab * n_embd`` weights).
    """

    count = chosen.value if chosen.known else None
    hub = hf_facts.parameters if hf_facts is not None else None
    if not isinstance(count, ParameterCount) or count.scope != "file":
        return chosen
    if hub is None or not hub.known or not isinstance(hub.value, ParameterCount):
        return chosen
    if hub.value.total is None or count.total is None:
        return chosen
    extra = count.total - hub.value.total
    why = ""
    if extra and count.embedding_elements == extra:
        why = ": the file stores the tied embedding matrix a second time as the output head"
    elif extra:
        why = f": {extra:+d} weights"
    detail = f"{hub.detail}; the served file stores {count.total} weights, per {chosen.detail}{why}"
    return replace(hub, detail=detail)


def _linked_hf_source(*layers: ModelCapabilities | None) -> HfRepoSource | None:
    """A metadata-only Hub layer for the repo a source LINKED these weights to, if any.

    Reached only when the endpoint's own dialect serves no Hub weights (so no
    full Hub layer was wired): OpenRouter's ``hugging_face_id``, a models.dev
    ``weights`` link, an overlay or user statement. No link, no lookup.
    """
    from clio_agent.providers.capabilities.hf_facts import HfMetadataSource  # noqa: PLC0415
    from clio_agent.providers.capabilities.hf_repo import is_repo_id  # noqa: PLC0415

    for layer in layers:
        if layer is not None and layer.hf_repo.known and is_repo_id(str(layer.hf_repo.value)):
            return HfMetadataSource(str(layer.hf_repo.value))
    return None


__all__ = [
    "HfRepoSource",
    "OverlaySource",
    "community_catalog_facts",
    "merge_model_layers",
    "model_parameter_count",
    "resolve_model_capabilities",
]
