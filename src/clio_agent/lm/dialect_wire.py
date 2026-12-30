"""Per-dialect wire placement/spelling for the request builder (model-capabilities
brief Part 7).

This module holds ONLY dialect knowledge -- facts about server SOFTWARE (which
request field a server recognizes, and where it must sit in the JSON body),
never a fact about any one model. It is the single place
:mod:`clio_agent.lm.request_builder` asks "how do I actually send this field
to THIS dialect", after the request builder has already decided WHICH fields
are effective (:mod:`clio_agent.providers.capabilities.accessor`).

**Placement.** Every field this module places lands in one of three spots:

* ``"top"`` -- a first-class ``dspy.LM``/LiteLLM kwarg (``top_p``,
  ``presence_penalty``, ``stop``, and, for the dialects LiteLLM has a real
  provider translator for, ``reasoning_effort``).
* ``"extra_body"`` -- nested under the ``extra_body`` kwarg, which every
  OpenAI-compatible LiteLLM transport (``openai``, ``hosted_vllm``,
  ``lm_studio``) forwards verbatim into the outgoing JSON body. This is where
  every field the brief's supplement table adds (``top_k``, ``min_p``,
  ``repeat_penalty``/``repetition_penalty``, ``chat_template_kwargs``) has
  always been sent (:mod:`clio_agent.lm.factory`'s prior ``_provider_lm_kwargs``
  used exactly this placement for ``top_k``/``min_p``), and it is also where
  this module places a dialect's own non-OpenAI-standard thinking field
  (llama.cpp/vLLM ``reasoning_effort``/``chat_template_kwargs``, Ollama
  ``think``, OpenRouter ``reasoning``/``provider``, Inception
  ``reasoning_effort``) -- LiteLLM has no
  dedicated translator for any of these fields on these dialects, so
  ``extra_body`` is the only placement LiteLLM is documented to forward
  as-is. This is a documented assumption (no live server call is in scope for
  this slice's resource budget); Part 9.3's live verification matrix is the
  place to confirm it against a real server and adjust one dialect's
  placement here if it turns out wrong -- nothing else in the request
  builder depends on which spot a field lands in.

Nothing here reaches the network and nothing here reads the effective
capabilities cache; every function is a pure ``(dialect, ...) -> value``
mapping so it is unit-testable without any handshake state.
"""

from __future__ import annotations

from typing import Any

from clio_agent.providers.capabilities.combine import ThinkingDecision
from clio_agent.providers.capabilities.dialects.openrouter import REQUIRE_PARAMETERS_FLAG
from clio_agent.providers.capabilities.records import ThinkingSpec
from clio_agent.providers.thinking_levels import LEVEL_BUDGET

#: Optional fields the brief names (Part 7 item 2) whose WIRE NAME differs by
#: dialect. A field absent from the inner mapping keeps its clio-internal name
#: unchanged. This is the "spelling" half of "the dialect decides placement
#: and spelling" -- vLLM spells the penalty ``repetition_penalty``, llama.cpp
#: spells the same concept ``repeat_penalty``.
PARAM_SPELLING_BY_DIALECT: dict[str, dict[str, str]] = {
    "llama_cpp": {"repetition_penalty": "repeat_penalty"},
    "lm_studio": {"repetition_penalty": "repeat_penalty"},
    "ollama": {"repetition_penalty": "repeat_penalty", "context_length": "num_ctx"},
    "vllm": {},  # "repetition_penalty" is already vLLM's own spelling.
}

#: The OpenAI-standard optional fields every dialect sends top-level -- LiteLLM's
#: own translator already knows their shape for any dialect.
_TOP_LEVEL_STANDARD_FIELDS: frozenset[str] = frozenset(
    {"top_p", "presence_penalty", "frequency_penalty", "seed", "stop"}
)

#: Fields a SPECIFIC dialect's own LiteLLM translator recognizes top-level
#: beyond the OpenAI-standard set -- e.g. LM Studio's real ``lm_studio``
#: custom_llm_provider already maps ``reasoning_effort`` natively (verified:
#: it appears in ``get_supported_openai_params(custom_llm_provider="lm_studio")``
#: with no supplement-table addition needed, unlike llama.cpp/vLLM where the
#: SAME field name is a supplement-table addition with no native translator at
#: all, and therefore must go through ``extra_body`` instead). openai/anthropic
#: are real LiteLLM providers that translate ``reasoning_effort``/``thinking``
#: natively; codex/claude_code are CustomLLM transports whose own
#: ``optional_params`` reader expects these exact top-level kwarg names
#: (never a JSON request body, so "extra_body" has no meaning for them at all).
_DIALECT_NATIVE_TOP_LEVEL_FIELDS: dict[str, frozenset[str]] = {
    "lm_studio": frozenset({"reasoning_effort"}),
    # ollama_chat puts every top-level kwarg it does not map itself into the
    # native /api/chat ``options`` object -- where Ollama reads these -- while
    # ``extra_body`` lands beside ``options`` and is ignored for sampling
    # (verified by capturing the request body LiteLLM sends).
    # ``reasoning_effort`` is /v1's own thinking switch (F040).
    "ollama": frozenset(
        {"top_k", "min_p", "repetition_penalty", "context_length", "reasoning_effort"}
    ),
    "openai": frozenset({"reasoning_effort"}),
    "anthropic": frozenset({"reasoning_effort", "thinking"}),
    "codex": frozenset({"codex_reasoning_effort"}),
    "claude_code": frozenset({"claude_code_thinking"}),
    "copilot": frozenset({"copilot_reasoning_effort"}),
}


def place_optional_param(extras: dict[str, Any], dialect: str, field: str, value: Any) -> None:
    """Mutate ``extras`` in place, placing one already-gated optional field.

    ``field`` is clio's own internal name (e.g. ``"repetition_penalty"``); this
    spells it for ``dialect`` and puts it top-level (the OpenAI-standard set,
    or a dialect's own natively-translated field,
    :data:`_DIALECT_NATIVE_TOP_LEVEL_FIELDS`) or under ``extra_body`` (every
    other field -- see the module docstring). Callers gate ``field`` against
    the effective accepted-parameter set BEFORE calling this -- this function
    only decides placement/spelling, never whether to send it.
    """

    wire_name = PARAM_SPELLING_BY_DIALECT.get(dialect, {}).get(field, field)
    top_level = (
        field in _TOP_LEVEL_STANDARD_FIELDS
        or field in _DIALECT_NATIVE_TOP_LEVEL_FIELDS.get(dialect, frozenset())
    )
    if top_level:
        extras[wire_name] = value
        return
    body = dict(extras.get("extra_body") or {})
    body[wire_name] = value
    extras["extra_body"] = body


def openrouter_require_parameters(extras: dict[str, Any]) -> None:
    """Set OpenRouter's ``provider: {require_parameters: true}`` (brief 7.3).

    Sent whenever an optional parameter reaches an OpenRouter request, so
    OpenRouter routes only to upstreams that actually honor every field this
    request sends, instead of silently dropping one at a routed provider that
    doesn't support it. :data:`REQUIRE_PARAMETERS_FLAG` is the dialect
    adapter's own constant (:mod:`clio_agent.providers.capabilities.dialects.
    openrouter`) so the spelling is written once.
    """

    body = dict(extras.get("extra_body") or {})
    body.update(REQUIRE_PARAMETERS_FLAG)
    extras["extra_body"] = body


def _effort_value(decision: ThinkingDecision, level: str) -> str | None:
    """The model's own literal wire value for CLIO level ``level``, or ``None``.

    ``None`` (fail closed, never guessed) when the model reports a non-empty
    ``levels`` set and ``level`` isn't in it -- the model told us exactly which
    levels it supports and this isn't one of them. Otherwise
    ``effort_by_level`` is the model's reported CLIO-level -> literal-value
    mapping (brief 4.1 ``ThinkingSpec``); a model with no specific mapping for
    this level is asked for the CLIO level name verbatim -- the common case
    for a served model whose template accepts the same
    ``low``/``medium``/``high`` vocabulary CLIO itself uses.
    """

    spec = decision.spec
    assert spec is not None
    if spec.levels and level not in spec.levels:
        return None
    return spec.effort_by_level.get(level, level)


def _budget_for_level(decision: ThinkingDecision, level: str, explicit_budget: int) -> int | None:
    """The token budget to send for ``level`` on a ``budget_tokens`` mechanism, or ``None``.

    An explicit ``thinking_budget`` override (``config.thinking_budget``, a
    real user setting) always wins. Otherwise the model's OWN per-level
    budget (``budget_by_level``, e.g. an overlay's ``budgetByLevel``) is sent
    for the level it names. ``None`` (fail closed, never guessed, like
    :func:`_effort_value`) when the model reports a non-empty ``levels`` set
    and ``level`` isn't in it. A model with no per-level schedule gets CLIO's
    generic ladder (:data:`clio_agent.providers.thinking_levels.LEVEL_BUDGET`),
    kept inside the model's own ``budget_range`` when it reports one -- the
    documented default schedule, never a per-model guess.
    """

    if explicit_budget > 0:
        return explicit_budget
    spec = decision.spec
    assert spec is not None
    if spec.levels and level not in spec.levels:
        return None
    own = spec.budget_by_level.get(level)
    if own is not None:
        return own
    budget = LEVEL_BUDGET.get(level, LEVEL_BUDGET["medium"])
    if spec.budget_range is not None:
        low, high = spec.budget_range
        budget = min(max(budget, low), high)
    return budget


#: Typed reason: a thinking level was requested for a model whose reasoning
#: levels are not known yet (no discovery has linked a model record). Unknown
#: is not unsupported: the requested effort is passed through in the dialect's
#: own effort field and the upstream decides.
REASONING_LEVELS_UNKNOWN = "reasoning_levels_unknown"


#: Typed reason: an explicit "off" was not sent because nothing states this
#: model's reasoning can be disabled (:attr:`ThinkingSpec.off_evidenced`). The
#: model's own default applies instead of a disable it may refuse.
REASONING_OFF_NOT_EVIDENCED = "reasoning_off_not_evidenced"

#: Transports where "off" holds for every model they serve: claude_code's is the
#: Agent SDK's own ``thinking={"type": "disabled"}`` option.
_TRANSPORT_OFF_DIALECTS: frozenset[str] = frozenset({"claude_code"})


def off_sendable(
    dialect: str,
    spec: ThinkingSpec | None,
    *,
    lm_studio_allowed_options: tuple[str, ...] | None = None,
) -> bool:
    """Whether an explicit "off" may reach the wire for this model on ``dialect``.

    Only on positive evidence: the model's own spec
    (:attr:`ThinkingSpec.off_evidenced`), LM Studio's reported
    ``allowed_options``, or a transport whose "off" holds for every model.
    The catalog offers "off" on exactly this answer, so what a person can pick
    is what gets sent.
    """

    if spec is None:
        return False
    if dialect in _TRANSPORT_OFF_DIALECTS:
        return True
    if dialect == "lm_studio" and lm_studio_allowed_options is not None:
        return bool({"off", "none"} & set(lm_studio_allowed_options))
    return spec.off_evidenced


def _unknown_levels_wire(dialect: str, level: str) -> dict[str, Any]:
    """Pass a requested effort through for a model with unknown reasoning levels.

    Each dialect's own effort field (dialect knowledge only). vLLM's
    OpenAI-compatible chat server reads a top-level ``reasoning_effort`` and
    hands it to the chat template, so an unknown vLLM model gets the level
    there (placed in the JSON body via ``extra_body``); its budget/template
    kwargs still need a per-model spec. A dialect with no effort-shaped field
    sends nothing and the caller records the level as unknown, not unsupported.
    """

    if dialect in {
        "openai",
        "anthropic",
        "lm_studio",
        "llama_cpp",
        "ollama",
        "inception",
        "vllm",
    }:
        return {"reasoning_effort": level}
    if dialect == "codex":
        return {"codex_reasoning_effort": level}
    if dialect == "copilot":
        return {"copilot_reasoning_effort": level}
    if dialect == "openrouter":
        return {"reasoning": {"effort": level}}
    if dialect == "claude_code":
        return {
            "claude_code_thinking": {"type": "adaptive", "display": "summarized", "effort": level}
        }
    return {}


def thinking_wire(
    dialect: str,
    decision: ThinkingDecision,
    *,
    level: str | None,
    lm_studio_allowed_options: tuple[str, ...] | None = None,
    budget_tokens: int = 0,
) -> dict[str, Any]:
    """Build the on/off/level thinking kwargs for one dialect (Part 7 item 4).

    ``decision`` is the effective :class:`ThinkingDecision`
    (:mod:`clio_agent.providers.capabilities.combine`). A KNOWN spec whose
    ``control`` is ``None`` (the model needs no control, ``none``/
    ``always_on``, or nothing offered can carry its mechanism -- "not
    controllable here", brief 5.5) returns ``{}``: that is a known "no".
    An UNKNOWN spec (no discovery has linked a model record yet) is not a
    "no": a requested level is passed through in the dialect's own effort
    field (:func:`_unknown_levels_wire`, typed
    :data:`REASONING_LEVELS_UNKNOWN`) and the upstream decides; off/unset
    sends nothing.

    ``level`` is the user's/shipped CLIO level. ``None`` means unset: nothing
    is sent on ANY dialect and the model's own default applies (a router such
    as ``openrouter/free`` picks its backing model per request, so no disable
    can be known to be valid). ``"off"`` is sent only where
    :func:`off_sendable` holds (:data:`REASONING_OFF_NOT_EVIDENCED`).
    ``budget_tokens`` is an explicit ``config.thinking_budget`` override, used
    only by the ``budget_tokens``-mechanism dialects (anthropic, claude_code,
    vLLM).

    Covers EVERY dialect the request builder configures an LM for --
    llama.cpp/vLLM/Ollama/LM Studio/OpenRouter (:data:`HTTP_DIALECTS`) and
    codex/claude_code/anthropic/openai (real cloud APIs and CLI/SDK
    transports, still driven by their own real per-model ``ThinkingSpec``
    now, never a second, provider-name-keyed mapping table).
    """

    if level is None:
        return {}
    if decision.spec is None:
        return {} if level == "off" else _unknown_levels_wire(dialect, str(level))
    if decision.control is None:
        return {}
    control = decision.control
    off = level == "off"
    if off and not off_sendable(
        dialect, decision.spec, lm_studio_allowed_options=lm_studio_allowed_options
    ):
        return {}
    # Guarded by `off` above: every branch below that reaches an
    # `_effort_value` call has a real, non-"off" level string in hand.
    wire_level = "" if off else str(level)

    if dialect == "llama_cpp":
        if control == "reasoning_effort":
            if off:
                return {"reasoning_effort": "none"}
            value = _effort_value(decision, wire_level)
            return {"reasoning_effort": value} if value is not None else {}
        return {"chat_template_kwargs": {"enable_thinking": not off}}

    if dialect == "vllm":
        if control == "thinking_token_budget":
            if off:
                return {"chat_template_kwargs": {"enable_thinking": False}}
            budget = _budget_for_level(decision, wire_level, budget_tokens)
            return {"thinking_token_budget": budget} if budget is not None else {}
        if control == "chat_template_kwargs":
            kwarg = decision.spec.template_kwarg or "enable_thinking"
            if off:
                return {"chat_template_kwargs": {kwarg: False}}
            if kwarg == "enable_thinking":
                return {"chat_template_kwargs": {kwarg: True}}
            # e.g. gpt-oss's own template kwarg IS its effort spelling.
            value = _effort_value(decision, wire_level)
            return {"chat_template_kwargs": {kwarg: value}} if value is not None else {}
        return {}

    if dialect == "ollama":
        # Turns reach Ollama's OpenAI-compatible /v1 surface (F037), which
        # ignores a top-level ``think`` and maps ``reasoning_effort`` onto it:
        # "none" disables thinking, any level enables it (F040).
        if off:
            return {"reasoning_effort": "none"}
        if decision.spec.levels:
            value = _effort_value(decision, wire_level)
            return {"reasoning_effort": value} if value is not None else {}
        return {"reasoning_effort": "high"}

    if dialect == "lm_studio":
        if control != "reasoning_effort":
            return {}
        if off:
            return {"reasoning_effort": "none"}
        value = _effort_value(decision, wire_level)
        if value is None:
            return {}
        if lm_studio_allowed_options is not None and value not in lm_studio_allowed_options:
            # Fail closed: LM Studio told us exactly which values this model
            # accepts and this one isn't among them.
            return {}
        return {"reasoning_effort": value}

    if dialect == "openrouter":
        if off:
            return {"reasoning": {"enabled": False}}
        if decision.spec.budget_range is not None and control == "thinking_token_budget":
            budget = _budget_for_level(decision, wire_level, budget_tokens)
            return {"reasoning": {"max_tokens": budget}} if budget is not None else {}
        value = _effort_value(decision, wire_level)
        return {"reasoning": {"effort": value}} if value is not None else {}

    if dialect == "openai":
        # OpenAI reasoning models: reasoning_effort=<level>, or "none" for an
        # off the model itself lists (off_sendable gated it above).
        if off:
            return {"reasoning_effort": "none"}
        value = _effort_value(decision, wire_level)
        return {"reasoning_effort": value} if value is not None else {}

    if dialect == "inception":
        # Mercury's effort vocabulary (instant/low/medium/high) is the model's
        # own: effort_by_level spells it (e.g. CLIO "minimal" -> "instant").
        # Reasoning is always on, so there is no "off" to send.
        if off:
            return {}
        value = _effort_value(decision, wire_level)
        return {"reasoning_effort": value} if value is not None else {}

    if dialect == "anthropic":
        if off:
            # The engine's own word; how a model is told, if it must be, is
            # append_only_wire's (a current model thinks unless it is told not to).
            return {"reasoning_effort": "off"}
        if control == "reasoning_effort":
            value = _effort_value(decision, wire_level)
            return {"reasoning_effort": value} if value is not None else {}
        # control == "anthropic_thinking": a model of before effort levels (4.5 and
        # earlier), the only ones that take a token budget; a later one refuses it.
        budget = _budget_for_level(decision, wire_level, budget_tokens)
        if budget is None:
            return {}
        return {"thinking": {"type": "enabled", "budget_tokens": budget}}

    if dialect == "codex":
        # Off sends an explicit "none" (an omitted value inherits the ambient
        # config.toml effort rather than disabling it) -- only for a model that
        # lists "none" (off_sendable, above): the backend refuses an unlisted
        # effort outright (live 2026-09-26: gpt-6-astra rejects 'none').
        if off:
            return {"codex_reasoning_effort": "none"}
        value = _effort_value(decision, wire_level)
        return {"codex_reasoning_effort": value} if value is not None else {}

    if dialect == "copilot":
        # The SDK's per-session reasoning_effort; off is sent only for a model
        # that lists "none" itself (off_sendable, above).
        if off:
            return {"copilot_reasoning_effort": "none"}
        value = _effort_value(decision, wire_level)
        return {"copilot_reasoning_effort": value} if value is not None else {}

    if dialect == "claude_code":
        if off:
            return {"claude_code_thinking": {"type": "disabled"}}
        if control == "effort":
            value = _effort_value(decision, wire_level)
            if value is None:
                return {}
            # "display": "summarized" un-redacts the CoT text -- the claude
            # CLI otherwise defaults the thinking display to signature-only.
            return {
                "claude_code_thinking": {
                    "type": "adaptive",
                    "display": "summarized",
                    "effort": value,
                }
            }
        # control == "claude_code_thinking": a token budget.
        budget = _budget_for_level(decision, wire_level, budget_tokens)
        if budget is None:
            return {}
        return {
            "claude_code_thinking": {
                "type": "enabled",
                "budget_tokens": budget,
                "display": "summarized",
            }
        }

    return {}


#: The HTTP dialects (a real JSON request body) among the set
#: :func:`thinking_wire` covers -- codex/claude_code/anthropic/openai are ALSO
#: covered by :func:`thinking_wire` (see its docstring) but are not HTTP
#: dialects in this sense, so this set exists only for callers that
#: specifically need to distinguish "has a request body at all" (there are
#: none left in this package; kept for that future distinction rather than
#: deleted, since it is still an accurate, meaningful partition).
HTTP_DIALECTS: frozenset[str] = frozenset(
    {"llama_cpp", "vllm", "ollama", "lm_studio", "openrouter"}
)


def apply_thinking_wire(extras: dict[str, Any], dialect: str, wire: dict[str, Any]) -> None:
    """Merge one dialect's thinking kwargs (:func:`thinking_wire`) into ``extras``.

    ``wire``'s top-level keys are placed via :func:`place_optional_param`
    (top-level for the OpenAI-standard set or a dialect's own natively-
    translated field, :data:`_DIALECT_NATIVE_TOP_LEVEL_FIELDS` -- e.g. LM
    Studio's ``reasoning_effort`` -- otherwise ``extra_body``), except
    ``chat_template_kwargs`` (merged, since thinking and a user's own
    ``chat_template_kwargs`` override may both want to contribute keys),
    ``thinking_token_budget`` (vLLM reads it at the top of the JSON body, which
    only ``extra_body`` reaches -- a top-level LM kwarg has no request-config
    spelling and would refuse the whole request), and OpenRouter's
    ``reasoning``/``provider`` keys (always ``extra_body`` -- OpenRouter-specific
    JSON body extensions with no OpenAI-standard shape at all).
    """

    for key, value in wire.items():
        if key == "chat_template_kwargs":
            body = dict(extras.get("extra_body") or {})
            merged = dict(body.get("chat_template_kwargs") or {})
            merged.update(value)
            body["chat_template_kwargs"] = merged
            extras["extra_body"] = body
        elif key == "thinking_token_budget" or dialect == "openrouter":
            body = dict(extras.get("extra_body") or {})
            body[key] = value
            extras["extra_body"] = body
        else:
            place_optional_param(extras, dialect, key, value)


__all__ = [
    "HTTP_DIALECTS",
    "PARAM_SPELLING_BY_DIALECT",
    "REASONING_LEVELS_UNKNOWN",
    "REASONING_OFF_NOT_EVIDENCED",
    "apply_thinking_wire",
    "off_sendable",
    "openrouter_require_parameters",
    "place_optional_param",
    "thinking_wire",
]
