"""Endpoint-record resolution: what a server's SOFTWARE accepts (brief 5.2).

The main source is LiteLLM's own provider layer
(``litellm.get_supported_openai_params(model, custom_llm_provider)``), which
already knows each provider's accepted request fields and how it translates
them -- reimplementing that per dialect is exactly what the brief forbids
("don't reimplement any of that"). ``custom_llm_provider`` is the SAME string
:mod:`clio_agent.providers.catalog` already calls ``litellm_prefix`` per
provider (``ollama_chat``, ``hosted_vllm``, ...), so no second mapping table is
needed.

For a self-hosted server LiteLLM has no dedicated provider for (llama.cpp) or
whose generic list under- or over-states reality (vLLM's extra sampling
knobs, LM Studio never accepting ``chat_template_kwargs``), :data:`SUPPLEMENT_TABLE`
is the ONE place that dialect knowledge lives -- a fact about the server
SOFTWARE, not about any model, which is exactly what the ground rules allow in
code. Each row says which LiteLLM gap it fills so it can be deleted the day
LiteLLM covers it.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from clio_agent.providers.capabilities.records import (
    EndpointCapabilities,
    Fact,
    FactSource,
    unknown,
)
from clio_agent.providers.custom_transports import CLIO_CUSTOM_LITELLM_PROVIDERS

logger = logging.getLogger(__name__)

# The shipped CLIO engines' tool contracts, rather than model-name assumptions.
TOOL_CALLING_BY_DIALECT: dict[str, tuple[Literal["native", "text"], str]] = {
    "codex": (
        "native",
        "CLIO Codex Direct engine sends native function tools and returns typed tool calls",
    ),
    "claude_code": (
        "text",
        "CLIO Claude Code engine renders CLIO tools into the prompt and parses typed tool calls",
    ),
    "copilot": (
        "text",
        "CLIO Copilot engine renders CLIO tools into the prompt; the runtime's own tools are off",
    ),
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class SupplementRow:
    """One dialect's correction to LiteLLM's ``get_supported_openai_params`` answer.

    Attributes:
        dialect: The dialect this row applies to (brief
            :class:`~clio_agent.providers.capabilities.records.EndpointCapabilities.dialect`
            values: ``llama_cpp``, ``vllm``, ``lm_studio``, ...).
        adds: Fields the server accepts that LiteLLM's generic answer omits.
        removes: Fields LiteLLM's generic answer implies but this server must
            NEVER receive (LM Studio + ``chat_template_kwargs``).
        fills_litellm_gap: Why this row exists -- delete it once LiteLLM's own
            provider layer covers the gap.
        min_version / max_version: Optional server-version bounds (inclusive),
            when the gap is version-specific. ``None`` means unbounded on that
            side.
    """

    dialect: str
    adds: frozenset[str] = frozenset()
    removes: frozenset[str] = frozenset()
    fills_litellm_gap: str = ""
    min_version: str | None = None
    max_version: str | None = None


#: brief 5.2 step 3. Only what LiteLLM's provider layer does not already cover.
SUPPLEMENT_TABLE: tuple[SupplementRow, ...] = (
    SupplementRow(
        dialect="llama_cpp",
        adds=frozenset(
            {"top_k", "min_p", "repeat_penalty", "reasoning_effort", "chat_template_kwargs"}
        ),
        fills_litellm_gap="llama.cpp has no dedicated LiteLLM provider at all",
    ),
    SupplementRow(
        dialect="vllm",
        adds=frozenset({"top_k", "min_p", "repetition_penalty", "chat_template_kwargs"}),
        fills_litellm_gap=(
            "hosted_vllm's generic OpenAI-shaped list omits vLLM's own sampling/template extras"
        ),
    ),
    SupplementRow(
        dialect="lm_studio",
        adds=frozenset({"top_k", "repeat_penalty"}),
        removes=frozenset({"chat_template_kwargs"}),
        fills_litellm_gap=(
            "LM Studio's OpenAI-compatible endpoint also takes top_k and repeat_penalty "
            "(its documented payload parameters), and must never receive "
            "chat_template_kwargs even where a generic OpenAI-shaped list would imply it"
        ),
    ),
    SupplementRow(
        dialect="ollama",
        adds=frozenset({"top_k", "min_p", "repeat_penalty", "num_ctx"}),
        removes=frozenset({"frequency_penalty"}),
        fills_litellm_gap=(
            "ollama_chat forwards Ollama's own options (top_k, min_p, repeat_penalty, "
            "num_ctx) but lists none of them, and maps frequency_penalty onto "
            "repeat_penalty, a different scale"
        ),
    ),
    SupplementRow(
        dialect="openrouter",
        adds=frozenset({"top_k", "min_p", "repetition_penalty"}),
        fills_litellm_gap=(
            "litellm's openrouter list is the generic OpenAI one; OpenRouter's API also "
            "takes top_k, min_p and repetition_penalty (each route's supported_parameters "
            "then narrows the set per model)"
        ),
    ),
)

#: Dialect knowledge (brief ground rules: server software, not model facts):
#: which wire controls exist for driving thinking on this server type, when
#: the model's own mechanism can use one of them (brief 5.5/7). Not gated on
#: ``accepted_params`` -- these are provider-translated fields LiteLLM (or the
#: server's own native API) accepts even when they don't appear verbatim in a
#: generic OpenAI-shaped params list.
THINKING_CONTROLS_BY_DIALECT: dict[str, frozenset[str]] = {
    "llama_cpp": frozenset({"reasoning_effort", "chat_template_kwargs"}),
    "vllm": frozenset({"chat_template_kwargs", "thinking_token_budget"}),
    "ollama": frozenset({"think"}),
    "lm_studio": frozenset({"reasoning_effort"}),
    "openrouter": frozenset({"reasoning_object"}),
    # anthropic offers BOTH controls: "reasoning_effort" (LiteLLM's own kwarg,
    # translated into thinking=adaptive + output_config.effort) when the model
    # reports adaptive-thinking effort levels, "anthropic_thinking" (a token
    # budget) for a model with no effort evidence -- combine.py's per-
    # mechanism priority picks whichever the model's own ThinkingSpec needs.
    "openai": frozenset({"reasoning_effort"}),
    "anthropic": frozenset({"reasoning_effort", "anthropic_thinking"}),
    # SDK/CLI transports (not an HTTP request body): the "control" here just
    # names which SDK option channel carries thinking, for combine.py's
    # control-priority selection -- lm/dialect_wire.py spells the actual
    # kwarg (codex_reasoning_effort / claude_code_thinking).
    "codex": frozenset({"reasoning_effort"}),
    "claude_code": frozenset({"effort", "claude_code_thinking"}),
    "copilot": frozenset({"reasoning_effort"}),
    # Inception's own reasoning_effort (instant/low/medium/high), sent as a
    # request-body field (lm/dialect_wire.py): CLIO's typed effort vocabulary
    # has no "instant", so it never rides the generic reasoning kwarg.
    "inception": frozenset({"reasoning_effort"}),
}

#: Dialect knowledge: structured-output modes a server type offers. Best-effort
#: and deliberately coarse -- refining this per model/version is later work;
#: what matters for this slice is that it is a typed, sourced fact rather than
#: an assumed True.
STRUCTURED_OUTPUT_MODES_BY_DIALECT: dict[str, frozenset[str]] = {
    "llama_cpp": frozenset({"json_schema", "gbnf"}),
    "vllm": frozenset({"json_schema"}),
    "ollama": frozenset({"json_schema"}),
    "lm_studio": frozenset({"json_schema"}),
    "openrouter": frozenset({"json_schema"}),
    "openai": frozenset({"json_schema", "json_object_schema"}),
    "anthropic": frozenset(),
    "claude_code": frozenset({"json_schema"}),
    "inception": frozenset({"json_schema"}),
}


def supplement_for(dialect: str) -> SupplementRow | None:
    """The dialect's :data:`SUPPLEMENT_TABLE` row, or ``None``."""
    return next((row for row in SUPPLEMENT_TABLE if row.dialect == dialect), None)


#: ``provider_kind`` values that already ARE their own dialect one-to-one
#: (brief Part 3: a kind chooses the wire format, and for these it happens to
#: uniquely name the server software too). ``argonne`` fronts vLLM (every ALCF
#: cluster runs a vLLM-backed gateway), so its dialect is ``vllm``, not the
#: bare kind.
_DIALECT_BY_KIND: dict[str, str] = {
    "ollama": "ollama",
    "lm_studio": "lm_studio",
    "anthropic": "anthropic",
    "codex": "codex",
    "claude_code": "claude_code",
    "copilot": "copilot",
    "argonne": "vllm",
}


def dialect_for_provider(provider_kind: str, litellm_prefix: str, provider_id: str) -> str:
    """Map a registry provider row to the endpoint-record ``dialect`` (brief 4.1).

    ``provider_kind`` only selects the wire FORMAT (brief Part 3) and
    collapses many real server types onto ``"openai"`` (llama.cpp, a bare
    vLLM server, and every genuine cloud OpenAI-compatible endpoint all share
    it), so it cannot be used as the dialect on its own. ``litellm_prefix``
    (LiteLLM's own ``custom_llm_provider`` name, e.g. ``"hosted_vllm"``)
    disambiguates the self-hosted dialects this slice's supplement table
    knows about; ``provider_id`` is consulted only as a last resort for a
    dialect LiteLLM has no dedicated provider for at all (llama.cpp).
    """

    if provider_kind in _DIALECT_BY_KIND:
        return _DIALECT_BY_KIND[provider_kind]
    if litellm_prefix == "hosted_vllm":
        return "vllm"
    lowered_id = (provider_id or "").lower()
    if "llama_cpp" in lowered_id or "llamacpp" in lowered_id or "llama.cpp" in lowered_id:
        return "llama_cpp"
    return litellm_prefix or provider_kind or "openai"


_LITELLM_WARMUP_LOCK = threading.Lock()
_LITELLM_WARMUP_IN_FLIGHT = False
_DEFERRED_ENDPOINTS: dict[tuple[str, str], tuple[EndpointCapabilities, dict[str, Any]]] = {}
LITELLM_WARMING_DETAIL = "litellm_warming: LiteLLM parameter catalog is warming in the background"


def _get_ready_litellm() -> Any | None:
    """Return ``litellm`` only after initialization finishes (never a partial module)."""
    from clio_agent.gact.server_boot import get_preloaded_litellm  # noqa: PLC0415

    return get_preloaded_litellm()


def _flush_deferred_endpoints() -> None:
    """Upgrade still-current warming endpoint records once ``litellm`` finishes initializing."""
    if _get_ready_litellm() is None:
        return
    from clio_agent.providers.capabilities import accessor, invalidation  # noqa: PLC0415

    upgraded_any = False
    while True:
        with _LITELLM_WARMUP_LOCK:
            if not _DEFERRED_ENDPOINTS:
                break
            pending = list(_DEFERRED_ENDPOINTS.values())
            _DEFERRED_ENDPOINTS.clear()
        for expected_caps, item in pending:
            key = (expected_caps.provider_id, expected_caps.api_base)
            if invalidation.get_endpoint_capabilities(key) is not expected_caps:
                continue
            try:
                caps = build_endpoint_capabilities(
                    expected_caps.provider_id,
                    expected_caps.api_base,
                    expected_caps.dialect,
                    item["model_id"],
                    custom_llm_provider=item["custom_llm_provider"],
                    multi_model=item["multi_model"],
                    server_version=expected_caps.server_version,
                    fingerprint=expected_caps.fingerprint,
                    allow_litellm_import=True,
                )
                if invalidation.replace_endpoint_capabilities_if_current(expected_caps, caps):
                    upgraded_any = True
            except Exception:  # noqa: BLE001 - best-effort upgrade of deferred capability records
                logger.debug(
                    "capabilities.endpoint: deferred refresh failed provider_id=%s",
                    expected_caps.provider_id,
                    exc_info=True,
                )
    if upgraded_any:
        accessor.clear_cache()


def _ensure_litellm_warming() -> None:
    """Start at most one background thread to preload ``litellm`` without stalling callers."""
    global _LITELLM_WARMUP_IN_FLIGHT  # noqa: PLW0603
    if _get_ready_litellm() is not None:
        return
    with _LITELLM_WARMUP_LOCK:
        if _LITELLM_WARMUP_IN_FLIGHT or _get_ready_litellm() is not None:
            return
        _LITELLM_WARMUP_IN_FLIGHT = True

    def _warm() -> None:
        global _LITELLM_WARMUP_IN_FLIGHT  # noqa: PLW0603
        loaded = False
        try:
            from clio_agent.gact.server_boot import ensure_litellm_preloaded  # noqa: PLC0415

            ensure_litellm_preloaded()
            loaded = _get_ready_litellm() is not None
        except Exception:  # noqa: BLE001 - logged; flag resets so later callers can retry
            logger.warning("capabilities.endpoint: background litellm warmup failed", exc_info=True)
        finally:
            with _LITELLM_WARMUP_LOCK:
                _LITELLM_WARMUP_IN_FLIGHT = False
        if loaded:
            _flush_deferred_endpoints()

    threading.Thread(target=_warm, name="clio-litellm-warmup", daemon=True).start()


def queue_deferred_endpoint_refresh(
    caps: EndpointCapabilities,
    *,
    model_id: str,
    custom_llm_provider: str,
    multi_model: bool = False,
) -> None:
    """Queue a recorded warming ``EndpointCapabilities`` for in-place upgrade once ready.

    Must be called after ``invalidation.record_endpoint_capabilities(caps)``.
    Upgrades immediately if ``litellm`` finished initializing before queueing;
    never supersedes newer endpoint records or re-inserts invalidated providers.
    """
    with _LITELLM_WARMUP_LOCK:
        _DEFERRED_ENDPOINTS[(caps.provider_id, caps.api_base)] = (
            caps,
            {
                "model_id": model_id,
                "custom_llm_provider": custom_llm_provider,
                "multi_model": multi_model,
            },
        )
        ready = _get_ready_litellm() is not None
    if ready:
        _flush_deferred_endpoints()
    else:
        _ensure_litellm_warming()


def _load_litellm(*, allow_import: bool) -> Any | None:
    """Return initialized ``litellm``; otherwise load (if allowed) or start warming."""
    loaded = _get_ready_litellm()
    if loaded is not None:
        return loaded
    if not allow_import:
        _ensure_litellm_warming()
        return None
    from clio_agent.gact.server_boot import ensure_litellm_preloaded  # noqa: PLC0415

    ensure_litellm_preloaded()
    loaded = _get_ready_litellm()
    if loaded is not None and _DEFERRED_ENDPOINTS:
        _flush_deferred_endpoints()
    return loaded


def resolve_accepted_params(
    dialect: str,
    model_id: str,
    *,
    custom_llm_provider: str,
    allow_litellm_import: bool = True,
) -> Fact[frozenset[str]]:
    """Resolve the accepted-parameter set for one endpoint (brief 5.2 steps 2-3).

    Args:
        dialect: The endpoint's dialect (see :data:`SUPPLEMENT_TABLE`).
        model_id: The model id passed through to LiteLLM (some providers'
            answers are model-sensitive).
        custom_llm_provider: LiteLLM's own provider name for this dialect --
            :mod:`clio_agent.providers.catalog`'s ``litellm_prefix``.
        allow_litellm_import: When ``False`` and ``litellm`` is not yet imported,
            starts a background preload and returns an honest warming ``unknown``
            fact instead of stalling a discovery or catalog request for ~8-13s.

    Returns:
        A ``Fact`` whose value is the accepted parameter set, or unknown when
        LiteLLM has no mapping for ``custom_llm_provider`` AND no supplement
        row adds anything (brief 5.2 step 5: total miss).
    """

    try:
        if custom_llm_provider in CLIO_CUSTOM_LITELLM_PROVIDERS:
            # clio's OWN transport (codex_direct, claude_code): once LiteLLM
            # has set its custom handler up it answers the generic OpenAI list for the
            # key, a default that says nothing about the transport. Decided from clio's
            # own list, never LiteLLM's mutable registration state, so the answer does
            # not depend on what ran (or was reset) earlier in the process.
            params = None
        else:
            litellm_mod = _load_litellm(allow_import=allow_litellm_import)
            if litellm_mod is None:
                return unknown(LITELLM_WARMING_DETAIL)

            params = litellm_mod.get_supported_openai_params(
                model=model_id, custom_llm_provider=custom_llm_provider
            )
    except Exception as exc:  # noqa: BLE001 - a broken litellm call degrades to unknown, logged
        logger.warning(
            "capabilities.endpoint: litellm.get_supported_openai_params failed "
            "dialect=%s custom_llm_provider=%s: %s",
            dialect,
            custom_llm_provider,
            exc,
        )
        params = None

    observed_at = _now_iso()
    known = params is not None
    accepted: set[str] = set(params) if params is not None else set()
    source: FactSource = "litellm" if known else "dialect"
    detail_parts: list[str] = []
    if not known:
        detail_parts.append(
            f"litellm has no mapping for custom_llm_provider={custom_llm_provider!r}"
        )

    supplement = supplement_for(dialect)
    if supplement is not None:
        if supplement.adds:
            accepted |= supplement.adds
            known = True
            detail_parts.append(f"+{sorted(supplement.adds)} ({supplement.fills_litellm_gap})")
        if supplement.removes:
            removed = accepted & supplement.removes
            accepted -= supplement.removes
            if removed:
                detail_parts.append(f"-{sorted(removed)} ({supplement.fills_litellm_gap})")

    if not known:
        return unknown("; ".join(detail_parts) or "no evidence for this dialect")
    return Fact(
        value=frozenset(accepted),
        source=source,
        observed_at=observed_at,
        detail="; ".join(detail_parts),
    )


def build_endpoint_capabilities(
    provider_id: str,
    api_base: str,
    dialect: str,
    model_id: str,
    *,
    custom_llm_provider: str,
    multi_model: bool = False,
    server_version: Fact[str] | None = None,
    fingerprint: str = "",
    allow_litellm_import: bool = True,
) -> EndpointCapabilities:
    """Build one :class:`EndpointCapabilities` for ``(provider_id, api_base)``.

    Pure given its inputs: no network call beyond what ``litellm`` itself does
    internally (none -- ``get_supported_openai_params`` is a local lookup).
    """

    observed_at = _now_iso()
    accepted = resolve_accepted_params(
        dialect,
        model_id,
        custom_llm_provider=custom_llm_provider,
        allow_litellm_import=allow_litellm_import,
    )
    thinking = THINKING_CONTROLS_BY_DIALECT.get(dialect, frozenset())
    structured = STRUCTURED_OUTPUT_MODES_BY_DIALECT.get(dialect, frozenset())
    tool_calling = TOOL_CALLING_BY_DIALECT.get(dialect)
    return EndpointCapabilities(
        provider_id=provider_id,
        api_base=api_base,
        dialect=dialect,
        server_version=server_version if server_version is not None else unknown(),
        accepted_params=accepted,
        thinking_controls=Fact(value=thinking, source="dialect", observed_at=observed_at)
        if thinking
        else unknown("dialect has no known thinking control"),
        tool_calling_mode=Fact(
            value=tool_calling[0],
            source="dialect",
            observed_at=observed_at,
            detail=tool_calling[1],
        )
        if tool_calling
        else unknown("no CLIO-owned tool transport"),
        structured_output_modes=Fact(value=structured, source="dialect", observed_at=observed_at)
        if structured
        else unknown("dialect has no known structured-output mode"),
        multi_model=multi_model,
        fingerprint=fingerprint,
    )


__all__ = [
    "LITELLM_WARMING_DETAIL",
    "STRUCTURED_OUTPUT_MODES_BY_DIALECT",
    "SUPPLEMENT_TABLE",
    "THINKING_CONTROLS_BY_DIALECT",
    "SupplementRow",
    "build_endpoint_capabilities",
    "dialect_for_provider",
    "queue_deferred_endpoint_refresh",
    "resolve_accepted_params",
    "supplement_for",
]
