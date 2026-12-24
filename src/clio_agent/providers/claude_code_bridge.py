"""Usage normalization for the Claude Code engine: a raw SDK result's usage and cost.

Pure translation, no I/O, no SDK import (duck-typed on ``getattr``).
"""

from __future__ import annotations

from typing import Any

_CLAUDE_FAMILY_ALIASES = frozenset({"sonnet", "opus", "haiku"})


def _bare_model_key(model: str, *, strip_1m: bool = True) -> str:
    """Normalize a model name for matching ``model_usage`` keys."""
    name = (model or "").strip().lower()
    if "/" in name:
        name = name.rsplit("/", 1)[1]
    if name.startswith("cc-"):
        name = name[3:]
    if strip_1m:
        name = name.removesuffix("[1m]")
    return name.strip()


def _positive_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _entry_prompt_tokens(raw: dict[str, Any]) -> int:
    return (
        int(raw.get("inputTokens", 0) or 0)
        + int(raw.get("cacheReadInputTokens", 0) or 0)
        + int(raw.get("cacheCreationInputTokens", 0) or 0)
    )


def _flat_prompt_tokens(raw_usage: dict[str, Any] | None) -> int:
    if not isinstance(raw_usage, dict):
        return 0
    return (
        int(raw_usage.get("input_tokens", 0) or 0)
        + int(raw_usage.get("cache_read_input_tokens", 0) or 0)
        + int(raw_usage.get("cache_creation_input_tokens", 0) or 0)
    )


def _matches_family_alias(entry_key: str, alias: str) -> bool:
    return (
        entry_key == alias
        or entry_key.startswith(f"claude-{alias}-")
        or f"-{alias}-" in entry_key
        or entry_key.endswith(f"-{alias}")
    )


def _select_serving_model_entry(
    raw_entries: list[tuple[str, dict[str, Any]]],
    requested_model: str,
    resolved_model: str,
) -> dict[str, Any] | None:
    """Return the single unambiguous ``model_usage`` entry for the serving model.

    Never falls back to guessing (such as picking the highest-input entry):
    if multiple models are reported and none uniquely identifies the requested
    model, returns ``None`` so callers do not teach :mod:`provider_measure`
    a helper model's window.
    """
    if not raw_entries:
        return None
    exact_targets = [
        key
        for key in (
            _bare_model_key(requested_model, strip_1m=False),
            _bare_model_key(resolved_model, strip_1m=False),
        )
        if key
    ]
    base_targets = [
        key
        for key in (
            _bare_model_key(requested_model, strip_1m=True),
            _bare_model_key(resolved_model, strip_1m=True),
        )
        if key
    ]
    if not base_targets:
        return raw_entries[0][1] if len(raw_entries) == 1 else None

    # 1. Exact match preserving [1m] suffix when present.
    exact = [
        raw for name, raw in raw_entries if _bare_model_key(name, strip_1m=False) in exact_targets
    ]
    if exact:
        return exact[0] if len(exact) == 1 else None

    # 2. Exact match after stripping [1m].
    base_exact = [
        raw for name, raw in raw_entries if _bare_model_key(name, strip_1m=True) in base_targets
    ]
    if base_exact:
        return base_exact[0] if len(base_exact) == 1 else None

    # 3. Version-suffixed match (e.g. claude-sonnet-5-6 -> claude-sonnet-5-6-20260501)
    #    or standard Claude family alias (sonnet / opus / haiku).
    matched: list[dict[str, Any]] = []
    for name, raw in raw_entries:
        key = _bare_model_key(name, strip_1m=True)
        if any(
            (target in _CLAUDE_FAMILY_ALIASES and _matches_family_alias(key, target))
            or (
                target not in _CLAUDE_FAMILY_ALIASES
                and (key.startswith(f"{target}-") or target.startswith(f"{key}-"))
            )
            for target in base_targets
        ):
            matched.append(raw)
    return matched[0] if len(matched) == 1 else None


def _serving_model_context(
    model_usage: dict[str, Any],
    requested_model: str,
    resolved_model: str,
    raw_usage: dict[str, Any] | None,
) -> tuple[int, int] | None:
    """Return ``(context_tokens, context_window)`` for one unambiguously matched model.

    Keeps per-prompt context distinct from aggregate multi-model billing: when
    multiple models appear in ``model_usage``, only the matched serving entry's
    own prompt tokens and ``contextWindow`` are accepted; never pairs a limit
    with tokens summed across models.
    """
    raw_entries = [(str(name), raw) for name, raw in model_usage.items() if isinstance(raw, dict)]
    entry = _select_serving_model_entry(raw_entries, requested_model, resolved_model)
    if entry is None:
        return None
    window = _positive_int(entry.get("contextWindow"))
    if window is None:
        return None
    prompt_tokens = _entry_prompt_tokens(entry)
    if prompt_tokens <= 0 and len(raw_entries) == 1:
        prompt_tokens = _flat_prompt_tokens(raw_usage)
    if prompt_tokens <= 0:
        return None
    return prompt_tokens, window


def sdk_result_usage(
    msg: Any,
    *,
    model: str = "",
    resolved_model: str = "",
) -> dict[str, Any]:
    """Normalize one Claude Agent SDK ``ResultMessage``'s usage + real cost.

    Duck-typed on ``getattr`` (never imports ``claude_agent_sdk``, keeping this
    module SDK-free).

    Token counts prefer the flat ``usage`` dict the SDK reports (Anthropic-style
    snake_case keys). Some CLI turns only populate the per-model camelCase
    ``model_usage`` breakdown (:class:`claude_agent_sdk.ModelUsage`) instead of
    the flat field -- when the flat dict reports nothing, this sums
    ``model_usage`` across every model that served the turn for aggregate
    billing rather than leaving billing tokens at zero.

    Cost prefers ``total_cost_usd`` -- the SDK's own real, subscription-priced
    number for this turn -- falling back to summing each model's ``costUSD``
    from ``model_usage`` when that field is absent. The returned dict omits
    ``cost_usd`` entirely (not ``0.0``) when NEITHER source reports anything,
    so a caller can tell "genuinely free" apart from "the SDK never told us"
    (#775 no silent fallback).

    Per-prompt context (``context_tokens`` and ``context_window``) is kept
    strictly distinct from aggregate billing: both are emitted only when
    ``model_usage`` unambiguously identifies the serving model for ``model``
    (or ``resolved_model``) with positive prompt tokens and a positive
    ``contextWindow``.
    """
    raw_usage = getattr(msg, "usage", None)
    flat_usage = dict(raw_usage) if isinstance(raw_usage, dict) else None
    usage = dict(flat_usage) if flat_usage is not None else {}
    model_usage = getattr(msg, "model_usage", None)
    model_usage = model_usage if isinstance(model_usage, dict) and model_usage else None

    if not (usage.get("input_tokens") or usage.get("output_tokens")) and model_usage:
        usage = {
            "input_tokens": sum(int(m.get("inputTokens", 0) or 0) for m in model_usage.values()),
            "output_tokens": sum(int(m.get("outputTokens", 0) or 0) for m in model_usage.values()),
            "cache_creation_input_tokens": sum(
                int(m.get("cacheCreationInputTokens", 0) or 0) for m in model_usage.values()
            ),
            "cache_read_input_tokens": sum(
                int(m.get("cacheReadInputTokens", 0) or 0) for m in model_usage.values()
            ),
        }

    cost_usd = getattr(msg, "total_cost_usd", None)
    if cost_usd is None and model_usage:
        costs = [float(m["costUSD"]) for m in model_usage.values() if "costUSD" in m]
        if costs:
            cost_usd = sum(costs)
    if cost_usd is not None:
        usage["cost_usd"] = float(cost_usd)

    if model_usage:
        context_reading = _serving_model_context(model_usage, model, resolved_model, flat_usage)
        if context_reading is not None:
            usage["context_tokens"], usage["context_window"] = context_reading
        elif sum(1 for entry in model_usage.values() if isinstance(entry, dict)) > 1:
            usage["aggregate_billing_only"] = True

    return usage


__all__ = ["sdk_result_usage"]
