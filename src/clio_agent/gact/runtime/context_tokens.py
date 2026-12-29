"""Token / context-window leaf machinery for the GACT server (#714 decomposition).

This module owns the pure, leaf-level helpers that measure prompt-token usage and
resolve a model's context window -- the inputs the expert forward's
auto-compaction reasons over. It is deliberately a *leaf*: it imports only
``dspy`` and :mod:`clio_agent.lm.tiktoken_count` (lazily, inside functions), stdlib,
the config resolver, and the fetched ``model-limits`` seed -- and has **zero**
``app.state`` coupling.
Folding it out before the heavily-coupled expert runtime keeps that later move
free of any ``app.py`` import.

Responsibilities:

* :func:`_last_prompt_tokens` -- the LAST LM call's prompt-token count (current
  window fullness), provider-exact when available, client-side otherwise.
* :func:`_resolve_expert_context_window` -- the auto-compaction denominator.
* :func:`_estimate_text_tokens` -- best-effort token count for arbitrary text.
* :func:`_autocompact_threshold` -- the configurable trigger fraction.
* :func:`_bucket_context_categories` + :data:`_CONTEXT_CATEGORY` -- map ARC's
  per-kind token attribution into ``/context``-style buckets.
* :func:`_arc_obs_value` -- coerce a tool observation into a serializable payload.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import Any

from clio_agent import conf
from clio_agent.arc.segments import _encode_safe
from clio_agent.gact.context_preferences_types import DEFAULT_AUTOCOMPACT_PCT


def _arc_obs_value(value: Any) -> Any:
    """Coerce a tool observation into a msgpack-serializable segment payload.

    Delegates to the ONE shared ingest coercion
    :func:`clio_agent.arc.segments._encode_safe` (#737 S2, caveat a). Before the
    unification this had its own shallow rule — JSON-natives passed through and
    ANYTHING exotic collapsed to ``str(value)`` — which DIVERGED from the log
    encoder ``_encode_safe`` (which recursively coerces dicts/lists/tuples/sets/
    pydantic/dataclass and only ``str()``s as a last resort). Two encoders over the
    same observation meant a working-set segment and its ``_events`` log twin could
    not be byte-identical, so the working-set could not be re-derived as a FOLD of
    the log. Routing both through ``_encode_safe`` retires the split: the observation
    a working-set atom stores is now byte-identical to the coercion every other
    log write uses, and the ~4-chars/token heuristic over it does not drift.

    Args:
        value: A raw tool observation of any type.

    Returns:
        The value coerced to a plain msgpack/JSON-native form (never raises).
    """
    return _encode_safe(value)


#: Traced (once per source and value) when an auto-compaction setting cannot be used.
AUTOCOMPACT_PCT_INVALID = "autocompact_pct_invalid"
AUTOMATIC_COMPACTION_INVALID = "automatic_compaction_invalid"
_REPORTED_INVALID: set[tuple[str, str, str]] = set()


def _report_invalid(reason: str, source: str, raw: Any, used: Any) -> None:
    """Trace a setting that cannot be used, once per (reason, source, value)."""
    key = (reason, source, repr(raw))
    if key in _REPORTED_INVALID:
        return
    _REPORTED_INVALID.add(key)
    from clio_agent.runtime import trace  # noqa: PLC0415

    trace.event("COMPACT", "%s source=%s value=%r using=%r", reason, source, raw, used)


def _autocompact_threshold() -> float:
    """The configurable 90%-style auto-compaction trigger fraction (0..1].

    Resolved via the config store (file → env ``CLIO_AUTOCOMPACT_PCT`` → the
    shared :data:`DEFAULT_AUTOCOMPACT_PCT`); the design recommends compacting
    below 0.90 so the summary is built from fuller context. A non-numeric or
    out-of-range value uses that same constant, traced once as
    :data:`AUTOCOMPACT_PCT_INVALID` (a typo must never wedge the auto-compaction
    path, nor be ignored silently).
    """
    raw = conf.resolve(
        "autocompact.pct",
        env="CLIO_AUTOCOMPACT_PCT",
        default=DEFAULT_AUTOCOMPACT_PCT,
    )
    try:
        v = conf.as_float(raw)
    except (ValueError, TypeError):
        v = -1.0
    if 0.0 < v <= 1.0:
        return v
    _report_invalid(AUTOCOMPACT_PCT_INVALID, "autocompact.pct", raw, DEFAULT_AUTOCOMPACT_PCT)
    return DEFAULT_AUTOCOMPACT_PCT


def _session_autocompact_preferences(
    metadata: Mapping[str, Any] | None,
) -> tuple[bool, float]:
    """Resolve the effective automatic-compaction controls for one session.

    Session metadata is the durable override plane; deployments still retain the
    configured global threshold as the fallback. An invalid persisted value (an older
    or manually edited session record) is not used, so it cannot wedge a turn; it is
    traced once (:data:`AUTOCOMPACT_PCT_INVALID`, :data:`AUTOMATIC_COMPACTION_INVALID`).
    """

    preferences = metadata.get("context_preferences") if isinstance(metadata, Mapping) else None
    if not isinstance(preferences, Mapping):
        return True, _autocompact_threshold()
    enabled = preferences.get("automatic_compaction", True)
    if not isinstance(enabled, bool):
        _report_invalid(AUTOMATIC_COMPACTION_INVALID, "session", enabled, True)
        enabled = True
    raw = preferences.get("autocompact_pct")
    if raw is None:
        return enabled, _autocompact_threshold()
    try:
        threshold = conf.as_float(raw)
    except (ValueError, TypeError):
        threshold = -1.0
    if not 0.0 < threshold <= 1.0:
        threshold = _autocompact_threshold()
        _report_invalid(AUTOCOMPACT_PCT_INVALID, "session", raw, threshold)
    return enabled, threshold


# OpenAI/tiktoken-native model markers. For these, ``clio_agent.lm.tiktoken_count``
# uses the matching OpenAI BPE encoding directly (without importing ``litellm``), so
# we spend it. For every other model a tiktoken fallback would load the ~40 MB OpenAI
# ``cl100k_base`` vocab only to produce an APPROXIMATE count — a disproportionate
# resident cost (the rank map is a native CoreBPE the heap tools can't even see; #930)
# for an estimate the auto-compaction threshold only needs to be non-zero and monotonic
# with context growth (see ``_last_prompt_tokens``' docstring). So non-tiktoken models
# use the ~4-chars/token heuristic that is already the declared fallback — same
# requirement, no 40 MB vocab pinned in server-main for the subscription-CLI providers.
_TIKTOKEN_MODEL_PREFIXES = (
    "gpt",
    "chatgpt",
    "o1",
    "o3",
    "o4",
    "codex",
    "text-",
    "davinci",
    "babbage",
    "curie",
    "ada",
)


def _model_uses_tiktoken(model: str) -> bool:
    """Whether ``model`` maps to an authoritative OpenAI tiktoken encoding.

    Cheap string check — never imports tiktoken/litellm (which would defeat the
    memory saving). LiteLLM uses the ``openai/`` provider prefix for
    OpenAI-compatible servers too (LM Studio, vLLM, local proxies), so strip the
    prefix first and match the model id rather than assuming every ``openai/``
    or ``azure/`` route is an OpenAI model."""
    m = str(model or "").lower().rsplit("/", 1)[-1].removeprefix("cc-").removeprefix("ft:")
    return any(m.startswith(p) for p in _TIKTOKEN_MODEL_PREFIXES)


_OBSERVED_AZURE_LOCK = threading.Lock()
#: Resource-scoped wire ``response.model`` observations for Azure deployments,
#: keyed strictly by ``(normalized_non_empty_api_base, normalized_deployment)``.
#: Value is the tiktoken-native wire model id, or ``None`` when wire evidence
#: proved the deployment serves a non-OpenAI model (overriding misleading aliases).
#: Never populated or queried without a known ``api_base``, and never used for
#: routing, billable pricing, or context-window inference.
_OBSERVED_AZURE_MODELS: dict[tuple[str, str], str | None] = {}
_OBSERVED_AZURE_CAP = 256


def _is_azure_deployment_route(model: str) -> bool:
    lowered = str(model or "").strip().lower()
    return lowered.startswith(("azure/", "azure_openai/"))


def _azure_deployment_name(model: str) -> str:
    if not _is_azure_deployment_route(model):
        return ""
    return str(model or "").strip().lower().split("/", 1)[1].strip()


def _normalize_api_base(api_base: Any) -> str:
    return str(api_base or "").strip().rstrip("/").lower()


def _entry_api_base(entry: Mapping[str, Any] | None) -> str:
    if not isinstance(entry, Mapping):
        return ""
    kwargs = entry.get("kwargs")
    if isinstance(kwargs, Mapping):
        return _normalize_api_base(kwargs.get("api_base"))
    return ""


def _wire_response_model(entry: Mapping[str, Any] | None) -> str:
    """Extract the upstream wire ``response.model`` reported by the endpoint, if any."""

    if not isinstance(entry, Mapping):
        return ""
    response = entry.get("response")
    if response is None:
        return ""
    raw = (
        response.get("model") if isinstance(response, Mapping) else getattr(response, "model", None)
    )
    return str(raw or "").strip()


def _observe_azure_wire_model(
    model: str, entry: Mapping[str, Any] | None, *, api_base: str = ""
) -> tuple[bool, str | None]:
    """Record an Azure deployment's observed wire model for token counting.

    Returns ``(observed, tiktoken_model)`` where ``observed`` is ``True`` iff
    ``entry`` carried a non-empty wire ``response.model``. The entry's own
    ``model`` and ``kwargs.api_base`` always take precedence over caller-supplied
    ambient values so mixed-turn calls never cache one resource's wire model
    under a conflicting or unproven identity. When wire evidence reports a
    non-OpenAI model (e.g. DeepSeek/Llama on Azure AI Foundry), ``None`` is
    stored for that ``(api_base, deployment)`` so callers do not fall back to a
    misleading alias.
    """

    if entry is None:
        return False, None
    entry_model = str(entry.get("model") or "").strip()
    caller_model = str(model or "").strip()
    effective_model = entry_model or caller_model
    deployment = _azure_deployment_name(effective_model)
    if not deployment:
        return False, None
    wire_model = _wire_response_model(entry)
    if not wire_model:
        return False, None
    resolved = wire_model if _model_uses_tiktoken(wire_model) else None
    entry_base = _entry_api_base(entry)
    caller_base = _normalize_api_base(api_base)
    # Only cache when the entry itself proves its model and endpoint (or when
    # caller_base explicitly matches the entry's own model and no entry_base
    # conflicts). Never pair an unproven ambient model with an entry's endpoint,
    # or an ambient endpoint with a different call's evidence.
    cache_base = ""
    if entry_model:
        if entry_base:
            cache_base = entry_base
        elif caller_base and (not caller_model or entry_model == caller_model):
            cache_base = caller_base
    if cache_base:
        key = (cache_base, deployment)
        with _OBSERVED_AZURE_LOCK:
            _OBSERVED_AZURE_MODELS[key] = resolved
            if len(_OBSERVED_AZURE_MODELS) > _OBSERVED_AZURE_CAP:
                _OBSERVED_AZURE_MODELS.pop(next(iter(_OBSERVED_AZURE_MODELS)))
    return True, resolved


def _resolve_tiktoken_model(
    model: str,
    *,
    entry: Mapping[str, Any] | None = None,
    api_base: str = "",
) -> str | None:
    """Resolve the tiktoken-native model id to use for token counting, or ``None``.

    For non-Azure routes, returns ``model`` iff ``_model_uses_tiktoken(model)``.
    For Azure deployment routes (``azure/<deployment>`` or
    ``azure_openai/<deployment>``), current trustworthy wire ``response.model``
    evidence ALWAYS takes precedence over the deployment alias. When ``entry``
    is supplied, its own ``model`` and ``kwargs.api_base`` take precedence over
    ambient caller arguments. Fallback reuse is keyed strictly to a known
    ``(api_base, deployment)`` and never guesses across resources or unscoped
    ledger entries.
    """

    caller_model = str(model or "").strip()
    caller_base = _normalize_api_base(api_base)
    effective_model = caller_model
    effective_base = caller_base
    if entry is not None:
        entry_model = str(entry.get("model") or "").strip()
        entry_base = _entry_api_base(entry)
        if entry_model:
            effective_model = entry_model
            effective_base = (
                entry_base
                if entry_base
                else (caller_base if (not caller_model or entry_model == caller_model) else "")
            )
        else:
            effective_base = ""
    if not effective_model:
        return None
    deployment = _azure_deployment_name(effective_model)
    if not deployment:
        return effective_model if _model_uses_tiktoken(effective_model) else None
    if entry is not None:
        observed, resolved = _observe_azure_wire_model(
            effective_model, entry, api_base=effective_base
        )
        if observed:
            return resolved
    if effective_base:
        # Check newest wire evidence in the active turn ledger strictly for this
        # exact (api_base, deployment) resource.
        from clio_agent.runtime.turn_lm_ledger import ledger_calls  # noqa: PLC0415

        for candidate in reversed(ledger_calls()):
            cand_model = str(candidate.get("model") or "")
            if _azure_deployment_name(cand_model) != deployment:
                continue
            if _entry_api_base(candidate) != effective_base:
                continue
            observed, resolved = _observe_azure_wire_model(
                cand_model or effective_model, candidate, api_base=effective_base
            )
            if observed:
                return resolved
        with _OBSERVED_AZURE_LOCK:
            key = (effective_base, deployment)
            if key in _OBSERVED_AZURE_MODELS:
                return _OBSERVED_AZURE_MODELS[key]
    return effective_model if _model_uses_tiktoken(effective_model) else None


def _heuristic_text_tokens(text: str) -> int:
    """~4-chars/token estimate — non-zero and monotonic with length (the only
    property the auto-compaction threshold needs for non-tiktoken models)."""
    return max(1, len(text) // 4)


def _heuristic_message_tokens(messages: Any) -> int:
    """~4-chars/token estimate over a chat ``messages`` list. Sums the string
    content of each message (dicts or objects), plus a small per-message framing
    constant so an empty-content turn still counts > 0."""
    total = 0
    try:
        for msg in messages or []:
            content = (
                msg.get("content") if isinstance(msg, Mapping) else getattr(msg, "content", "")
            )
            if isinstance(content, str):
                total += len(content)
            elif isinstance(content, (list, tuple)):
                for block in content:
                    if isinstance(block, Mapping):
                        total += len(str(block.get("text", "")))
                    else:
                        total += len(str(block))
            elif content is not None:
                total += len(str(content))
            total += 4  # per-message role/framing overhead
    except Exception:  # noqa: BLE001,S110 - estimate is best-effort; monotonic is what matters
        pass
    return max(1, total // 4)


def _provider_prompt_tokens(entry: Mapping[str, Any] | None = None) -> int:
    """A call's prompt by the provider's own count, in the window's units.

    ``entry`` is a turn-ledger call entry (the turn's newest call by default). The
    provider's count is read against the limit it enforces
    (:mod:`clio_agent.lm.provider_measure`). A window above that limit gets the count
    as the same share of it, so a threshold over the window fires when the prompt
    nears the provider's limit. A window at or below it (a working context the person
    chose) gets the count itself: shrinking it by window/limit would let the prompt
    run past the chosen window to the provider's own limit. 0 when the call carries no
    such reading.
    """
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.lm.provider_measure import provider_prompt_reading  # noqa: PLC0415
    from clio_agent.runtime.turn_lm_ledger import last_call  # noqa: PLC0415

    if entry is None:
        entry = last_call()
    reading = provider_prompt_reading(entry.get("response")) if entry else None
    if reading is None:
        return 0
    tokens, limit = reading
    window = _ctx.active_react_context_window()
    if not window or window <= limit:
        return tokens
    return -(-tokens * window // limit)


def _usage_is_aggregate_billing(entry: Mapping[str, Any] | None = None) -> bool:
    """Whether ``entry``'s usage totals aggregate multiple models rather than one prompt."""
    from clio_agent.runtime.turn_lm_ledger import last_call  # noqa: PLC0415

    if entry is None:
        entry = last_call()
    response = entry.get("response") if isinstance(entry, Mapping) else None
    provider_data = (
        response.get("provider_data")
        if isinstance(response, Mapping)
        else getattr(response, "provider_data", None)
    )
    return (
        isinstance(provider_data, Mapping) and provider_data.get("aggregate_billing_only") is True
    )


def _last_prompt_tokens() -> int:
    """The LAST LM call's prompt-token count (0 if it cannot be determined).

    Each send is the full prompt, so this single value IS current window fullness
    (not a running sum). A provider that enforces its limit on its own count of the
    prompt reports that count (:func:`_provider_prompt_tokens`), and it wins: it is
    the size the provider acts on. Otherwise the source is the provider-exact
    ``prompt_tokens`` from
    ``dspy.track_usage()``. Some providers (e.g. the ALCF/Argonne vLLM endpoint)
    report ``prompt_tokens: 0`` — in that case we fall back to a client-side
    estimate (:mod:`clio_agent.lm.tiktoken_count` for tiktoken-native models,
    or the ~4-chars/token heuristic otherwise) over the LAST call's actual
    messages (the turn's newest call in its LM ledger). Approximate, but
    non-zero and monotonic with context growth, which is what the threshold needs.
    """
    import dspy  # noqa: PLC0415

    from clio_agent.gact.runtime.ambient_lm import resolve_active_lm  # noqa: PLC0415

    # Resolve the LM through the ambient guard: inside an expert/main
    # ``dspy.context`` this is the bound profile LM (the normal auto-compaction
    # path); outside one it falls through to the boot default AND records a
    # structured ``ambient_lm_default`` reason so the miss is queryable (#818).
    lm = resolve_active_lm(site="context_tokens._last_prompt_tokens")
    model = str(getattr(lm, "model", "") or "")

    # 0. The provider's own count of the prompt it held, when it reports one: it
    # enforces its limit on that count, which can run well above the billed tokens.
    provider_tokens = _provider_prompt_tokens()
    if provider_tokens > 0:
        return provider_tokens
    # 1. Provider-exact prompt_tokens from the usage tracker (skip when the call's
    # usage totals aggregate multiple models rather than the serving prompt).
    tracker = (
        None if _usage_is_aggregate_billing() else getattr(dspy.settings, "usage_tracker", None)
    )
    data = getattr(tracker, "usage_data", None) if tracker is not None else None
    if data:
        try:
            entries = data.get(model)
            if not entries:  # fall back to the most-recently-populated model
                for v in reversed(list(data.values())):
                    if v:
                        entries = v
                        break
            pt = int(entries[-1].get("prompt_tokens", 0) or 0) if entries else 0
            if pt > 0:
                return pt
        except Exception:  # noqa: BLE001,S110 - cached prompt-token lookup best-effort; falls through
            pass

    # 2. Provider didn't report prompt_tokens: count the last call's real messages.
    try:
        from clio_agent.runtime.turn_lm_ledger import last_call  # noqa: PLC0415

        last = last_call()
        messages = last.get("messages") if last else None
        if last and messages:
            # Preserve the last call's own (model, api_base) pair: ``last_call()``
            # is the newest call across *all* LMs in the turn, so never attribute
            # its wire evidence to a conflicting or unproven ambient LM identity.
            entry_model = str(last.get("model") or "").strip()
            call_model = entry_model or model
            call_api_base = _entry_api_base(last) if entry_model else ""
            tokenizer_model = _resolve_tiktoken_model(
                call_model, entry=last, api_base=call_api_base
            )
            if tokenizer_model:
                from clio_agent.lm.tiktoken_count import count_message_tokens  # noqa: PLC0415

                return int(count_message_tokens(tokenizer_model, messages))
            return _heuristic_message_tokens(messages)
    except Exception:  # noqa: BLE001,S110 - client-side estimator optional; returns 0
        pass
    return 0


# ARC segment kind -> Claude-Code-``/context``-style category for the per-agent breakdown.
_CONTEXT_CATEGORY: dict[str, str] = {
    "system": "system",
    "user": "messages",
    "tool_def": "tools",
    "thought": "reasoning",
    "tool_call": "tool_calls",
    "observation": "observations",
    "summary": "summary",
    "lm_io": "io",
    "extract_io": "io",
    "answer": "io",
}


def _bucket_context_categories(
    tokens_by_kind: dict[str, int], used_tokens: int, live_tokens: int
) -> dict[str, int]:
    """Bucket ARC's per-kind token attribution into ``/context``-style categories, plus a
    ``framing`` entry = ``used_tokens - live_tokens`` (the system-prompt + tool-schema
    overhead the model sees but ARC does not store/edit), when the model-grounded
    ``used_tokens`` is known and exceeds the ARC-attributed ``live_tokens``."""
    cats: dict[str, int] = {}
    for kind, toks in tokens_by_kind.items():
        cat = _CONTEXT_CATEGORY.get(kind, "other")
        cats[cat] = cats.get(cat, 0) + int(toks)
    if used_tokens > 0 and (used_tokens - live_tokens) > 0:
        cats["framing"] = used_tokens - live_tokens
    return {k: v for k, v in cats.items() if v}


def _estimate_text_tokens(text: str) -> int:
    """Best-effort token count for a piece of text via the active model's tokenizer
    (:mod:`clio_agent.lm.tiktoken_count` for tiktoken-native models), falling back to a
    ~4-chars/token heuristic. Non-tiktoken models use the heuristic directly so the
    ~40 MB cl100k vocab is never pinned to produce an approximate count (#930)."""
    if not text:
        return 0
    try:
        from clio_agent.gact.runtime.ambient_lm import resolve_active_lm  # noqa: PLC0415

        # Bound profile LM inside a ``dspy.context``; boot default (recorded as an
        # ``ambient_lm_default`` reason) outside one — never a silent ambient read.
        lm = resolve_active_lm(site="context_tokens._estimate_text_tokens")
        model = str(getattr(lm, "model", "") or "")
        # Resolve the model FIRST, then decide — loading tiktoken only when its
        # count is authoritative keeps the OpenAI vocab out of memory for every
        # other provider (and avoids importing litellm purely to count).
        lm_kwargs = getattr(lm, "kwargs", None)
        lm_api_base = str(lm_kwargs.get("api_base") or "") if isinstance(lm_kwargs, Mapping) else ""
        tokenizer_model = _resolve_tiktoken_model(model, api_base=lm_api_base)
        if tokenizer_model:
            from clio_agent.lm.tiktoken_count import count_text_tokens  # noqa: PLC0415

            return int(count_text_tokens(tokenizer_model, text))
    except Exception:  # noqa: BLE001,S110 - tokenizer optional; falls back to ~4-chars/token
        pass
    return _heuristic_text_tokens(text)


#: Traced (once per provider and error) when the refreshed model list cannot be read
#: for the prompt budget the provider reported.
PROVIDER_PROMPT_BUDGET_UNREADABLE = "provider_prompt_budget_unreadable"


def _provider_prompt_budget(cfg: Any) -> int | None:
    """The prompt budget the provider itself reported for the bound model, or None.

    Read from the provider's refreshed model list (the model-catalog overlay), only
    for a row whose limit came from that same listing (its ``context_source`` is the
    entry's discovery ``source``), never a catalog guess recorded beside it. A row
    that reports the total window (``context_window_field`` =
    ``max_context_window_tokens``) has its reported output limit reserved out of it,
    as the provider does before it admits a prompt.
    """
    from clio_agent.providers.model_discovery.overlay import (  # noqa: PLC0415
        OverlayMalformedError,
        overlay_models_wire,
    )

    provider_id = str(getattr(cfg, "provider_id", "") or "")
    kind = str(getattr(cfg, "provider", "") or "")
    model = str(getattr(cfg, "model", "") or "")
    if not (provider_id or kind) or not model:
        return None
    try:
        wire = overlay_models_wire(provider_id or kind, kind)
    except OverlayMalformedError as exc:
        _report_invalid(PROVIDER_PROMPT_BUDGET_UNREADABLE, provider_id or kind, str(exc), None)
        return None
    if wire is None:
        return None
    bare = model.split("/", 1)[1] if kind and model.startswith(f"{kind}/") else model
    row = next(
        (
            m
            for m in wire["models"]
            if isinstance(m, Mapping) and str(m.get("id") or "") in (model, bare)
        ),
        None,
    )
    if row is None or row.get("context_source") != wire["source"]:
        return None
    window = row.get("context_window")
    if not isinstance(window, int) or window <= 0:
        return None
    output = row.get("output_limit")
    if row.get("context_window_field") == "max_context_window_tokens" and isinstance(output, int):
        return window - output if 0 < output < window else window
    return window


def _normalize_claude_code_model(model: str) -> str:
    """Strip provider and legacy ``cc-`` prefixes from a Claude Code model id."""
    bare = model.strip()
    if bare.startswith("claude_code/"):
        bare = bare.split("/", 1)[1]
    if bare.startswith("cc-"):
        bare = bare[3:]
    return bare


def _resolve_expert_context_window(cfg: Any) -> int:
    """Resolve the expert model's context window (the auto-compaction denominator).

    The window :func:`_listed_context_window` resolves, bounded by the prompt limit
    the provider last enforced for this model in this process (a response's own
    count or a refusal, :func:`clio_agent.lm.provider_measure.enforced_window`): a
    provider may admit less than its model list reports (GitHub Copilot lists
    1,050,000 for gpt-6.2-sol and refuses above 272,000).
    """
    from clio_agent.lm.provider_measure import enforced_window  # noqa: PLC0415

    kind = str(getattr(cfg, "provider", "") or "")
    model = str(getattr(cfg, "model", "") or "")
    key_list: list[str] = []
    if kind == "claude_code" and model:
        bare = _normalize_claude_code_model(model)
        key_list.extend([f"claude_code/{bare}", bare])
    key_list.append(model)
    if kind and model and not model.startswith(f"{kind}/"):
        key_list.append(f"{kind}/{model}")
    keys = tuple(dict.fromkeys(k for k in key_list if k))
    return enforced_window(_listed_context_window(cfg), *keys)


def _listed_context_window(cfg: Any) -> int:
    """Resolve the expert model's context window from configuration and model lists.

    Ladder: (0) the working context a person chose for this provider/model
    (:mod:`clio_agent.gact.providers.working_context`, bounded by the model's
    reported maximum); (1) handshake-discovered ``chosen_context``/``context_window`` on the
    config; (2) the prompt budget the provider reported in its own model list
    (:func:`_provider_prompt_budget`); (3) the offline catalog ladder
    (:func:`clio_agent.providers.handshake.sources.lookup_native_context`: the
    fetched LiteLLM cost map's disk cache, then the model-limits DB). The
    provider's reported budget also bounds rungs (0) and (1): a window above what
    the provider admits would let a prompt grow past its limit before compacting.
    Never a copy bundled in a wheel, never a network call on this hot path.
    Returns 0 when unknown (auto-compaction stays off; dspy's reactive truncation
    remains the backstop).
    """
    from clio_agent.gact.providers.working_context import (  # noqa: PLC0415
        bounded,
        working_context_for,
    )

    reported = _provider_prompt_budget(cfg)
    chosen = working_context_for(cfg)
    if chosen:
        return bounded(chosen, reported)
    for attr in ("chosen_context", "context_window"):
        v = getattr(cfg, attr, None)
        if v:
            return bounded(int(v), reported)
    if reported:
        return reported
    model = str(getattr(cfg, "model", "") or "")
    if not model:
        return 0
    from clio_agent.providers.handshake.sources import lookup_native_context  # noqa: PLC0415

    if str(getattr(cfg, "provider", "") or "") == "claude_code":
        from clio_agent.providers.capabilities.dialects import claude_code  # noqa: PLC0415

        normalized = _normalize_claude_code_model(model)
        bare = normalized.removesuffix(claude_code.EXTENDED_CONTEXT_SUFFIX)
        return claude_code.served_context_window(normalized, lookup_native_context(bare)) or 0
    return lookup_native_context(model) or 0
