"""anthropic/openai ``ThinkingSpec`` sourcing: how each model is told how much to think.

Claude models go by their version (:mod:`clio_agent.providers.anthropic_models`): a map that
lags behind a release would have a new model asked for a token budget, which it refuses. OpenAI
models are read from the LiteLLM community map, a network-free lookup of its packaged or cached
copy.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from clio_agent.providers.anthropic_models import effort_levels, thinking_off
from clio_agent.providers.capabilities.records import Fact, ThinkingSpec, unknown
from clio_agent.providers.thinking_levels import LEVEL_ORDER

logger = logging.getLogger(__name__)

_EFFORT_LADDER: tuple[str, ...] = ("low", "medium", "high")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ordered(levels: Any) -> tuple[str, ...]:
    values = {str(v) for v in levels} if isinstance(levels, (list, tuple, set)) else set()
    return tuple(level for level in LEVEL_ORDER if level in values)


def _litellm_info(model: str) -> dict[str, Any]:
    """The fetched LiteLLM community map's raw entry for ``model``, or ``{}``.

    Reads through :mod:`clio_agent.providers.handshake.sources.litellm_catalog`
    -- the SAME source the live model map uses -- instead of calling
    ``litellm.get_model_info()`` directly. ``allow_fetch=False``: this runs on
    a handshake/discovery path and must never block on a live fetch; it reads
    the disk cache or the litellm wheel's own packaged map only.
    """

    from clio_agent.providers.handshake.sources.litellm_catalog import (  # noqa: PLC0415
        lookup_litellm_info,
    )

    matched = lookup_litellm_info(model, allow_fetch=False)
    if matched is not None and matched[1]:
        return matched[1]
    logger.debug("cloud_thinking: no litellm model info for %r", model)
    return {}


def openai_effort_levels(model: str) -> tuple[str, ...] | None:
    info = _litellm_info(model)
    if not info.get("supports_reasoning"):
        return None
    levels = list(_EFFORT_LADDER)
    for level, flag in (("minimal", "minimal"), ("xhigh", "xhigh"), ("off", "none")):
        if info.get(f"supports_{flag}_reasoning_effort"):
            levels.append(level)
    return _ordered(levels)


def build_thinking_spec_anthropic(model_id: str) -> Fact[ThinkingSpec]:
    """The anthropic ``ThinkingSpec`` fact for one model (effort levels, else a token budget)."""

    observed_at = _now_iso()
    levels = effort_levels(model_id)
    if levels:
        off = ("off",) if thinking_off(model_id) is not None else ()
        return Fact(
            ThinkingSpec(mechanism="effort_levels", levels=(*off, *levels), effort_by_level={}),
            "dialect",
            observed_at,
            "anthropic API: adaptive thinking with effort levels, by the model's version",
        )
    # The models before effort levels take a thinking token budget. No model-specific ceiling
    # is known, so budget_range stays None and the request builder falls back to CLIO's own
    # generic level->budget ladder (providers.thinking_levels.LEVEL_BUDGET).
    return Fact(
        ThinkingSpec(mechanism="budget_tokens"),
        "dialect",
        observed_at,
        "anthropic API: thinking token budget (the model has no effort levels)",
    )


def build_thinking_spec_openai(model_id: str) -> Fact[ThinkingSpec]:
    """The openai ``ThinkingSpec`` fact for one model, or unknown with no evidence."""

    observed_at = _now_iso()
    effort = openai_effort_levels(model_id)
    if not effort:
        return unknown("litellm: no supports_reasoning evidence for this model")
    return Fact(
        ThinkingSpec(mechanism="effort_levels", levels=effort, effort_by_level={}),
        "litellm",
        observed_at,
        "litellm model map supports_reasoning / supports_*_reasoning_effort",
    )


def local_thinking_spec(dialect: str, model_id: str) -> Fact[ThinkingSpec]:
    """The model's ``ThinkingSpec`` fact for a cloud dialect with a per-model story.

    Only anthropic and openai have one here (pure, network-free LiteLLM
    introspection); every other dialect answers unknown rather than a guess.
    Shared by the openai-compatible handshake and the request builder's
    local-first resolution, so both read the same fact.
    """
    if dialect == "anthropic":
        return build_thinking_spec_anthropic(model_id)
    if dialect == "openai":
        return build_thinking_spec_openai(model_id)
    return unknown("no per-model thinking source for this dialect")


__all__ = [
    "build_thinking_spec_anthropic",
    "build_thinking_spec_openai",
    "local_thinking_spec",
    "openai_effort_levels",
]
