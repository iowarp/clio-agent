"""Per-turn usage/token/cost rollup for the GACT turn engine (#767 Phase B).

Slice 1 of the ``turn.py`` decomposition: the cost + token rollup that used to
live inline in ``_run_turn_in_background`` moves here as a free function taking
:class:`~clio_agent.gact.turn_state.TurnState` first (the gact seam convention).

The rollup is behavior-preserving — it mutates ``state.turn_tokens`` in place and
reassigns the ``state.turn_cost`` scalar, exactly as the former linear body did
(TRICKY #3 in the Phase B spec). Real DSPy predictions do not always populate
``.tokens`` / ``.cost_usd`` directly, so the usage is summed over the calls the turn
made (its LM ledger, which every thread and the LM loop share), then a character-based
estimate — but only when the LM actually fired this turn.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.gact.providers.config import _current_lm_model_id
from clio_agent.gact.usage import (
    _estimate_cost_usd,
    _estimated_prompt_usage,
    _last_prompt_usage_from_turn_calls,
    _price_table_match,
    _turn_call_count,
    _usage_from_turn_calls,
)

if TYPE_CHECKING:
    from clio_agent.gact.turn_state import TurnState

logger = logging.getLogger(__name__)


def _effective_turn_model_id(state: "TurnState") -> str:
    """Return the provider/model that actually owned this turn."""

    runtime = state.agent_runtime if isinstance(state.agent_runtime, Mapping) else {}
    model = runtime.get("model")
    if isinstance(model, Mapping):
        provider_id = str(model.get("provider_id") or "")
        model_id = str(model.get("model_id") or "")
        if provider_id and model_id:
            return f"{provider_id}/{model_id}"
        if model_id:
            return model_id
    return _current_lm_model_id()


def _effective_turn_api_base(state: "TurnState", model_id: str) -> str:
    """Return the ``api_base`` of the provider config owning ``model_id``, if known."""

    turn_cfg = getattr(state, "turn_provider_config", None)
    global_cfg = getattr(
        getattr(getattr(state.app, "state", None), "agent", None), "_provider_config", None
    )
    cfg = turn_cfg if turn_cfg is not None else global_cfg
    if cfg is None or not _config_matches_usage_model(cfg, model_id):
        return ""
    return str(getattr(cfg, "api_base", "") or "").strip()


def roll_up_usage(state: "TurnState", pred: Any) -> None:
    """Roll the turn's token counts + cost into ``state`` (#767 Phase B).

    Mutates ``state.turn_tokens`` in place and writes ``state.turn_cost``. Pulls
    usage from the prediction's ``.tokens`` when present; otherwise sums the calls
    this turn made (planner + expert + chat), falling back to a character-based
    estimate when the upstream proxy reports zero usage but the LM demonstrably
    fired.

    Args:
        state: The active turn's mutable working set.
        pred: The forward prediction to harvest usage from.
    """

    # A hook may have sent the turn's requests to another model: the turn names that one.
    from clio_agent.lm.model_routes import answered_runtime  # noqa: PLC0415

    state.agent_runtime = answered_runtime(state.agent_runtime, state.calls_start)

    # cost + token rollup. Real DSPy
    # predictions don't always populate .tokens / .cost_usd
    # directly — sum the turn's calls (works across threads + streaming).
    raw_tokens = getattr(pred, "tokens", None)
    if raw_tokens is not None:
        for key in state.turn_tokens:
            if isinstance(raw_tokens, dict):
                v = raw_tokens.get(key, 0)
            else:
                v = getattr(raw_tokens, key, 0)
            state.turn_tokens[key] = int(v or 0)
    else:
        # Sum the calls this turn made (planner + expert + chat), then fall
        # back to a character-based estimate when the upstream proxy reports
        # zero (some OpenAI-compatible proxies don't populate usage on chunked
        # replies).
        made_calls = _turn_call_count() > state.calls_start
        usage = _usage_from_turn_calls(state.calls_start)
        for key in state.turn_tokens:
            state.turn_tokens[key] = int(usage.get(key, 0) or 0)
        state.turn_cost = float(usage.get("cost_usd", 0.0) or 0.0)
        state.turn_cost_known = bool(usage.get("cost_known", False))
        # Char-based fallback only when the LM actually fired
        # this turn (it made calls) but the upstream proxy
        # reported zero usage. Don't synthesize numbers when
        # there was no real call (e.g. unit tests with a fake
        # agent that bypasses dspy.LM entirely).
        if made_calls:
            # Record WHICH estimate strategies fired this turn so the degraded
            # rollup is queryable instead of silent (#772). One structured
            # warning per turn, not per strategy.
            estimate_strategies: list[str] = []
            if state.turn_tokens["output"] == 0 and state.answer_text:
                state.turn_tokens["output"] = max(1, len(state.answer_text) // 4)
                estimate_strategies.append("output_chars_div_4")
            if state.turn_tokens["input"] == 0 and state.enriched_text:
                state.turn_tokens["input"] = max(1, len(state.enriched_text) // 4)
                estimate_strategies.append("input_chars_div_4")
            if not state.turn_cost_known:
                # A second attempt keyed off the turn's effective LM model id
                # (the calls' ``last_model`` may be blank for providers
                # that omit it per-entry). Still honestly unknown when this
                # model id has no price-table entry either (#775 no silent
                # fallback -- state.turn_cost stays 0.0 and NOT "known").
                model_id = _effective_turn_model_id(state)
                state.turn_cost = _estimate_cost_usd(
                    model_id,
                    state.turn_tokens["input"],
                    state.turn_tokens["output"],
                )
                state.turn_cost_known = _price_table_match(model_id) is not None
                estimate_strategies.append("price_table_estimate")
            if estimate_strategies:
                logger.warning(
                    "usage rollup degraded to an estimate because the LM fired "
                    "but reported zero usage "
                    "reason=usage_estimated strategy=%s session=%s",
                    ",".join(estimate_strategies),
                    state.sid,
                )
    if not state.turn_cost_known:
        pred_cost = getattr(pred, "cost_usd", None)
        if pred_cost is not None:
            state.turn_cost = float(pred_cost or 0.0)
            state.turn_cost_known = True
    state.last_prompt_usage = _last_prompt_usage_from_turn_calls(state.calls_start)
    if (
        not state.last_prompt_usage
        and state.enriched_text
        and str(getattr(pred, "answer", "") or "")
    ):
        model_id = _effective_turn_model_id(state)
        state.last_prompt_usage = _estimated_prompt_usage(
            state.enriched_text,
            model_id,
            api_base=_effective_turn_api_base(state, model_id),
        )


def _config_matches_usage_model(cfg: Any, usage_model: str) -> bool:
    """Return whether ``cfg`` owns the LM call that reported ``usage_model``."""

    model = str(getattr(cfg, "model", "") or "").strip()
    if not model or not usage_model:
        return False
    if usage_model == model or usage_model.endswith("/" + model):
        return True
    if str(getattr(cfg, "provider", "") or "") == "claude_code":
        from clio_agent.gact.runtime.context_tokens import (  # noqa: PLC0415
            _normalize_claude_code_model,
        )

        return _normalize_claude_code_model(usage_model) == _normalize_claude_code_model(model)
    return False


def context_usage_metadata_patch(
    state: "TurnState", session: Any, assistant_msg: Any
) -> dict[str, Any] | None:
    """Return the ``{"context_usage_by_scope": ...}`` metadata patch for finalize.

    Moved out of ``turn_finalize.py`` (#1333 ratchet payment). Records this turn's
    prompt usage under the scope that actually ran it (the turn's invocation/active
    agent, falling back to the session's pinned agent, then "main"), keyed onto
    the session metadata's running per-scope map so a multi-agent session's usage
    stays attributable per scope rather than overwritten by whichever agent ran
    last. ``None`` when the turn recorded no usage (nothing to patch).
    """

    if not state.last_prompt_usage:
        return None
    current_usage = (
        getattr(session, "metadata", {}).get("context_usage_by_scope", {})
        if session is not None
        else {}
    )
    usage_by_scope = dict(current_usage) if isinstance(current_usage, dict) else {}
    session_agent = getattr(session, "agent", {})
    session_agent_id = (
        str(session_agent.get("id") or "") if isinstance(session_agent, Mapping) else ""
    )
    usage_scope = state.invocation_agent_id or state.active_agent_id or session_agent_id or "main"
    from clio_agent.gact.runtime.context_tokens import _resolve_expert_context_window

    turn_cfg = getattr(state, "turn_provider_config", None)
    global_cfg = getattr(
        getattr(getattr(state.app, "state", None), "agent", None), "_provider_config", None
    )
    cfg = turn_cfg if turn_cfg is not None else global_cfg
    usage_model = str(state.last_prompt_usage.get("model") or "")
    window = (
        _resolve_expert_context_window(cfg)
        if cfg is not None and _config_matches_usage_model(cfg, usage_model)
        else 0
    )
    if not window and usage_model:
        from clio_agent.lm.provider_measure import enforced_window  # noqa: PLC0415

        window = enforced_window(0, usage_model)
    usage_by_scope[usage_scope] = {
        **state.last_prompt_usage,
        "turn_id": state.turn_id,
        "recorded_at": assistant_msg.updated_at,
        **({"window_tokens": window} if window else {}),
    }
    return {"context_usage_by_scope": usage_by_scope}


def model_usage_after_turn(state: "TurnState", session: Any) -> dict[str, dict[str, Any]]:
    """The session's per-model rollup with this turn added under the model that ran it.

    Stored on the session (``usage_by_model``) so spend by account and model is read
    from the session records, never by replaying transcripts.
    """

    rows = {ref: dict(row) for ref, row in (getattr(session, "usage_by_model", None) or {}).items()}
    tokens = state.turn_tokens
    if not any(tokens.values()):
        return rows
    ref = _effective_turn_model_id(state) or "unknown/unknown"
    if "/" not in ref:
        ref = f"unknown/{ref}"
    row = {
        "tokens_input": 0,
        "tokens_cached": 0,
        "tokens_output": 0,
        "cost_usd": 0.0,
        "turns": 0,
        "turns_without_cost": 0,
        **rows.get(ref, {}),
    }
    rows[ref] = row
    row["tokens_input"] += int(tokens.get("input", 0))
    row["tokens_cached"] += int(tokens.get("cache_read", 0)) + int(tokens.get("cache_write", 0))
    row["tokens_output"] += int(tokens.get("output", 0))
    if state.turn_cost_known:
        row["cost_usd"] += float(state.turn_cost)
    else:
        row["turns_without_cost"] += 1
    row["turns"] += 1
    return rows
