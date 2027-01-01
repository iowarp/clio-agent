"""LM construction/factory layer.

Extracted from :mod:`clio_agent.config` (#769). ``clio_agent.config`` re-exports
every public name here so historical import seams (and their monkeypatch points)
keep working; new code should import from :mod:`clio_agent.lm.factory` directly.
"""

from __future__ import annotations

import logging
import traceback
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

if TYPE_CHECKING:  # pragma: no cover
    import dspy

    from clio_agent.config import LMProviderConfig

from clio_agent.lm.request_builder import build_request_kwargs
from clio_agent.providers.codex.constants import LITELLM_PROVIDER as _CODEX_LITELLM_PREFIX

_dspy_cache = None
logger = logging.getLogger(__name__)


def _defer_tiktoken_enabled() -> bool:
    """Whether to defer litellm's eager ~40 MB cl100k_base load (``lm.defer_tiktoken``).

    Default on; a pure lazy-loading optimisation (see :mod:`clio_agent.lm.lazy_tiktoken`).
    Operators can disable it with ``lm.defer_tiktoken`` / ``CLIO_LM_DEFER_TIKTOKEN``.
    """
    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    return conf.resolve(
        "lm.defer_tiktoken", env="CLIO_LM_DEFER_TIKTOKEN", default=True, cast=conf.as_bool
    )


def _dspy():
    """Return the dspy module, importing it on first call (memoised).

    Mirrors ``clio_agent.config._dspy``: dspy is imported lazily because a
    top-level ``import dspy`` costs several seconds on some frameworks Pythons
    and this module is on hot boot paths.
    """
    global _dspy_cache  # noqa: PLW0603
    if _dspy_cache is None:
        from clio_agent.gact.server_boot import ensure_dspy_preloaded  # noqa: PLC0415

        _dspy_cache = ensure_dspy_preloaded()
    return _dspy_cache


def _construct_lm(*, model: str, **lm_kwargs: Any) -> dspy.LM:
    """Construct a dspy.LM that emits an ``lm.call`` trace event per call.

    The LM carries the ``lm.call`` callback, so each call folds into the canonical
    trace when a GACT turn is active (an audit row only otherwise: CLI/optimizer).
    """
    _dspy()  # ensure dspy is importable/configured before constructing the LM
    endpoint = urlparse(str(lm_kwargs.get("api_base") or ""))
    # No URL userinfo, query, API keys or prompt text in construction diagnostics.
    logger.info("lm constructed model=%s endpoint_host=%s", model, endpoint.hostname or "default")
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug(
            "lm construction callers=%s",
            " <- ".join(frame.name for frame in traceback.extract_stack(limit=8)[:-1]),
        )
    from clio_agent.lm.call_trace import LM_CALL_TRACE  # noqa: PLC0415 - dspy stays lazy
    from clio_agent.lm.policy import lm_retries  # noqa: PLC0415

    lm_kwargs.setdefault("num_retries", lm_retries())
    if model.startswith("hosted_vllm/"):
        from clio_agent.lm.attention_lm import attention_lm_class  # noqa: PLC0415

        return attention_lm_class()(model=model, callbacks=[LM_CALL_TRACE], **lm_kwargs)
    from clio_agent.lm.admitted_dspy import AdmittedLM  # noqa: PLC0415

    return AdmittedLM(model=model, callbacks=[LM_CALL_TRACE], **lm_kwargs)


def create_lm(config: LMProviderConfig) -> dspy.LM:
    """Create a dspy.LM instance from provider config.

    For openai/anthropic, uses the provider prefix (e.g., 'openai/gpt-4o-mini').
    For lm_studio, uses 'openai/{model}' with custom api_base. For ollama, uses
    the 'ollama_chat/{model}' route (see :func:`_connection_kwargs` for
    the ``/v1`` base it needs).
    For codex/claude_code, uses a provider-specific prefix routed through
    the LiteLLM ``CustomLLM`` registered by ``providers.*_litellm``.

    Args:
        config: LM provider configuration

    Returns:
        Configured dspy.LM instance

    Raises:
        ProviderNotAllowed: The policy does not allow the provider. Every model CLIO runs
            is built here, so none of a provider off the list can be.
    """
    from clio_agent.policy.model_providers import require_provider  # noqa: PLC0415

    require_provider(
        config.provider_id or config.provider, server_id=config.server_id, at="create_lm"
    )
    from clio_agent.lm.pool_liveness import install_pool_liveness  # noqa: PLC0415

    install_pool_liveness()  # pooled connections stay reusable past fd 1024
    if config.provider == "codex":
        return _record_identity(_codex_direct_lm(config), config)
    if config.provider == "claude_code":
        return _record_identity(_claude_code_lm(config), config)
    if config.provider == "copilot":
        return _record_identity(_copilot_lm(config), config)
    # A blank LM Studio model is discovered first: when nothing serves it, the call
    # fails here, before the LM stack (litellm, ~100 MB resident once imported) loads
    # for a model that cannot run -- e.g. the idle background memory pass.
    _resolve_lm_studio_model_if_needed(config)
    # Defer litellm's eager ~40 MB cl100k_base tiktoken load until first real
    # encode (see lm.lazy_tiktoken). MUST run before the provider import below,
    # which is the first ``import litellm`` in the server. Config-gated so an
    # operator can opt out; default on. Never raises.
    if _defer_tiktoken_enabled():
        from clio_agent.lm.lazy_tiktoken import install_lazy_cl100k  # noqa: PLC0415

        install_lazy_cl100k()
    else:
        # Opted out of the lazy proxy: litellm's import loads cl100k eagerly, so the
        # vendored rank files still need repairing first (see lm.tiktoken_vendored).
        from clio_agent.lm.tiktoken_vendored import repair_vendored_rank_files  # noqa: PLC0415

        repair_vendored_rank_files()
    from clio_agent.gact.server_boot import ensure_litellm_preloaded  # noqa: PLC0415

    ensure_litellm_preloaded()
    if _defer_tiktoken_enabled():
        # After litellm is imported (by the provider registration above): stop its
        # response-cost recount from re-materialising the ~40 MB cl100k vocab on the
        # first turn. clio does not consume litellm's response_cost (#930).
        from clio_agent.lm.lazy_tiktoken import disable_litellm_cost_recount  # noqa: PLC0415

        disable_litellm_cost_recount()
    model_name = _resolve_model_name(config)

    extras = build_request_kwargs(config)
    connection = _connection_kwargs(config)
    lm = _construct_lm(
        model=model_name,
        # A keyless local server has no credential: an empty key is omitted, never sent.
        **({"api_key": config.api_key} if config.api_key else {}),
        max_tokens=_output_cap(config),
        model_type="chat",
        # iowarp/clio-agent#8: disable DSPy LM cache so token usage
        # always lands in dspy.settings.usage_tracker (cache_hits
        # short-circuit before add_usage fires). Real serving means
        # identical prompts should still bill — accounting matters
        # more than the small spend saved on duplicate questions.
        cache=False,
        **connection,
        **_engine_kwargs(config),
        **extras,
    )
    # Only the Anthropic Messages API takes images/documents inside a tool result;
    # every chat-completions server takes text-only tool rows (lm15 refuses media there).
    lm._clio_tool_result_media = (
        "native" if _resolved_litellm_prefix(config) == "anthropic" else "user_message"
    )
    # The Messages API caches only what a block mark covers: mark the growing history.
    lm._clio_cache_history = _resolved_litellm_prefix(config) == "anthropic"
    # A model that takes changes appended gets a conversation that only grows.
    lm._clio_append_only = _appends_changes(config)
    # These stateless chat requests propose local function calls; the loop
    # executes them only after receiving a complete response. SDK/native-tool
    # engines retain their own recovery policy. vLLM-served presets (local vLLM,
    # the Argonne gateways) speak the same stateless chat-completions protocol.
    lm._clio_stream_recovery = _resolved_litellm_prefix(config) in _STATELESS_CHAT_PREFIXES
    lm._clio_max_request_images = _max_request_images()
    return _record_identity(lm, config)


def _appends_changes(config: LMProviderConfig) -> bool:
    """Whether requests of ``config``'s model are append-only; its engine is made ready."""
    if _resolved_litellm_prefix(config) != "anthropic":
        return False
    from clio_agent.lm import append_only_wire  # noqa: PLC0415
    from clio_agent.providers.anthropic_models import appends_changes  # noqa: PLC0415

    append_only_wire.install()
    return appends_changes(config.model)


def _max_request_images() -> int | None:
    """Images one request may carry: ``None`` = no known cap, 0 = the model takes none."""
    from clio_agent import conf  # noqa: PLC0415 - read when the LM is built

    if not conf.resolve(
        "lm.accepts_images", env="CLIO_LM_ACCEPTS_IMAGES", default=True, cast=conf.as_bool
    ):
        return 0
    cap = conf.resolve(
        "lm.max_request_images", env="CLIO_LM_MAX_REQUEST_IMAGES", default=0, cast=conf.as_int
    )
    return cap if cap > 0 else None


#: LiteLLM prefixes whose engine is a stateless OpenAI-compatible chat-completions
#: request: a generation interrupted before any answer can be requested again.
_STATELESS_CHAT_PREFIXES = frozenset({"openai", "hosted_vllm"})


def _record_identity(lm: Any, config: LMProviderConfig) -> Any:
    """Tag the LM with its catalog identity and join the running turn's usage ledger."""
    # Keep the catalog identity on the LM so the generic stream tap can label
    # provider-native reasoning without inferring identity from a LiteLLM prefix.
    # Codex and Claude Code own their established stream semantics and are
    # explicitly excluded from the generic provider bridge.
    provider_id = config.provider_id or str(config.provider)
    try:
        lm._clio_provider_id = provider_id
        lm._clio_provider_config = replace(config, provider_options=dict(config.provider_options))
        lm._clio_reasoning_fallback = provider_id not in {"codex", "claude_code", "copilot"}
    except Exception:  # noqa: BLE001,S110 - never let tagging break LM construction
        pass
    from clio_agent.lm.resources import record_created_lm  # noqa: PLC0415

    record_created_lm(lm)
    return lm


def _claude_code_bare_model(config: LMProviderConfig) -> str:
    """The Claude Code model id without any transport prefix a persisted value carries."""
    return config.model.removeprefix("claude_code/").removeprefix("cc-")


def _claude_code_disable_1m(config: LMProviderConfig, bare: str) -> bool:
    """Whether ``config`` explicitly caps a 1M-capable Claude model to 200K."""
    from clio_agent.gact.providers.working_context import (  # noqa: PLC0415
        saved_working_context,
        working_context_for,
    )
    from clio_agent.providers.capabilities.dialects.claude_code import (  # noqa: PLC0415
        EXTENDED_CONTEXT_SUFFIX,
        STANDARD_CONTEXT_WINDOW,
    )

    if bare.endswith(EXTENDED_CONTEXT_SUFFIX):
        return False
    provider_id = str(getattr(config, "provider_id", "") or config.provider or "claude_code")
    saved = saved_working_context(provider_id, bare) or working_context_for(config)
    maximum = config.context_window or config.native_context_window
    if saved is not None and saved <= STANDARD_CONTEXT_WINDOW:
        return maximum is None or int(maximum) > STANDARD_CONTEXT_WINDOW
    chosen = config.chosen_context
    if chosen is not None and 0 < int(chosen) <= STANDARD_CONTEXT_WINDOW:
        return maximum is not None and int(maximum) > STANDARD_CONTEXT_WINDOW
    return False


def _claude_code_lm(config: LMProviderConfig) -> Any:
    """Claude Code: a ``dspy.LM`` on the Claude Code SDK engine pair.

    The thinking config is the engine's (fixed per LM, part of the session key); the
    remaining generation kwargs stay on the LM for callers that build their
    ``Request.config`` from them.
    """
    import dspy  # noqa: PLC0415

    from clio_agent.lm.call_trace import LM_CALL_TRACE  # noqa: PLC0415
    from clio_agent.lm.policy import lm_retries  # noqa: PLC0415
    from clio_agent.providers.claude_code_engine import (  # noqa: PLC0415
        AsyncClaudeCodeEngine,
        ClaudeCodeEngine,
    )
    from clio_agent.providers.claude_code_options import (  # noqa: PLC0415
        with_context_limit,
        with_output_cap,
    )

    if not config.model.strip():
        raise ValueError("No model configured for LM provider 'claude_code'")
    bare = _claude_code_bare_model(config)
    extras = build_request_kwargs(config)
    thinking = with_output_cap(extras.pop("claude_code_thinking", None), config.max_tokens)
    thinking = with_context_limit(thinking, disable_1m=_claude_code_disable_1m(config, bare))
    generation = {k: v for k, v in extras.items() if not k.startswith("claude_code_")}
    if config.max_tokens:
        generation["max_tokens"] = config.max_tokens
    lm = dspy.LM(
        f"claude_code/{bare}",
        engine=ClaudeCodeEngine(bare, thinking=thinking),
        async_engine=AsyncClaudeCodeEngine(bare, thinking=thinking),
        cache=False,
        num_retries=lm_retries(),
        model_type="chat",
        callbacks=[LM_CALL_TRACE],
        **generation,
    )
    lm._clio_tool_result_media = "native"  # the engine sends tool-result media natively
    return lm


def _copilot_bare_model(config: LMProviderConfig) -> str:
    """The Copilot model id without the transport prefix a persisted value may carry."""
    return config.model.removeprefix("copilot/")


def _copilot_lm(config: LMProviderConfig) -> Any:
    """GitHub Copilot: a ``dspy.LM`` on the Copilot SDK engine pair.

    The reasoning effort is a per-session SDK option, so it lives on the engine
    (part of the session settings); the other generation kwargs stay on the LM.
    """
    import dspy  # noqa: PLC0415

    from clio_agent.lm.call_trace import LM_CALL_TRACE  # noqa: PLC0415
    from clio_agent.lm.policy import lm_retries  # noqa: PLC0415
    from clio_agent.providers.copilot.engine import (  # noqa: PLC0415
        AsyncCopilotEngine,
        CopilotEngine,
    )

    if not config.model.strip():
        raise ValueError("No model configured for LM provider 'copilot'")
    bare = _copilot_bare_model(config)
    extras = build_request_kwargs(config)
    effort = extras.pop("copilot_reasoning_effort", None)
    generation = {k: v for k, v in extras.items() if not k.startswith("copilot_")}
    if config.max_tokens:
        generation["max_tokens"] = config.max_tokens
    lm = dspy.LM(
        f"copilot/{bare}",
        engine=CopilotEngine(bare, reasoning_effort=effort),
        async_engine=AsyncCopilotEngine(bare, reasoning_effort=effort),
        cache=False,
        num_retries=lm_retries(),
        model_type="chat",
        callbacks=[LM_CALL_TRACE],
        **generation,
    )
    lm._clio_tool_result_media = "native"  # images and PDFs ride as SDK blob attachments
    return lm


def _codex_direct_lm(config: LMProviderConfig) -> Any:
    """Codex direct: a ``dspy.LM`` on the Codex HTTP SSE engine pair.

    The reasoning effort rides the request config (``reasoning_effort``); the
    per-conversation ``prompt_cache_key`` is declared so the loop sends it.
    ``max_tokens`` is intentionally omitted because ChatGPT plan usage rejects
    ``max_output_tokens``.
    """
    import dspy  # noqa: PLC0415

    from clio_agent.lm.call_trace import LM_CALL_TRACE  # noqa: PLC0415
    from clio_agent.lm.policy import lm_retries  # noqa: PLC0415
    from clio_agent.providers.codex.direct_engine import (  # noqa: PLC0415
        AsyncCodexDirectEngine,
        CodexDirectEngine,
    )

    if not config.model.strip():
        raise ValueError("No model configured for LM provider 'codex'")
    bare = _codex_bare_model(config)
    extras = build_request_kwargs(config)
    effort = extras.pop("codex_reasoning_effort", None)
    generation = {k: v for k, v in extras.items() if not k.startswith("codex_")}
    if effort is not None:
        # lm15 spells Codex's "none" as "off" (sent back as effort "none").
        generation["reasoning_effort"] = "off" if effort == "none" else effort
    lm = dspy.LM(
        f"{_CODEX_LITELLM_PREFIX}/{bare}",
        engine=CodexDirectEngine(bare),
        async_engine=AsyncCodexDirectEngine(bare),
        cache=False,
        num_retries=lm_retries(),
        model_type="chat",
        callbacks=[LM_CALL_TRACE],
        **generation,
    )
    lm._clio_prompt_cache_key = True
    lm._clio_stream_recovery = True  # each call resends the whole conversation
    lm._clio_tool_result_media = "native"  # Responses tool outputs carry images and files
    return lm


def _codex_bare_model(config: LMProviderConfig) -> str:
    """The Codex model id without any transport prefix a persisted value may carry."""
    return (
        config.model.removeprefix(f"{_CODEX_LITELLM_PREFIX}/")
        .removeprefix("codex_direct/")
        .removeprefix("codex/")
        .removeprefix("cg-")
    )


def _resolved_litellm_prefix(config: LMProviderConfig) -> str:
    """The LiteLLM provider prefix for ``config``'s catalog preset.

    Falls back to ``config.provider`` (the wire kind) when no preset row
    matches. codex/claude_code never reach this — :func:`_resolve_model_name`
    prefixes those itself — so this only serves the OpenAI-compatible and
    native (``ollama_chat``) dialects. Shared by :func:`_resolve_model_name`
    and :func:`_connection_kwargs` so the catalog lookup isn't duplicated.
    """
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415

    preset = get_provider(getattr(config, "provider_id", "") or config.provider)
    return preset.litellm_prefix if preset is not None else config.provider


def _connection_kwargs(config: LMProviderConfig) -> dict[str, str]:
    """Build the ``api_base`` kwarg the LM engine needs to reach ``config``'s endpoint.

    ``dspy.LM`` (DSPy 3.4) runs on its vendored lm15 engine, whose router
    maps the ``ollama_chat`` prefix onto its OpenAI-chat-bound ``ollama``
    preset: it POSTs ``<api_base>/chat/completions``, so the base must be
    Ollama's OpenAI-compatible ``/v1`` surface (F037). The earlier rule --
    strip ``/v1`` because LiteLLM's native provider appends ``/api/chat``
    (iowarp/clio-agent#1413) -- sent every turn to ``/chat/completions`` at
    the host root, a 404. A base saved either way is normalized here.

    The ``anthropic`` provider runs on DSPy's native Messages engine (see
    :func:`_engine_kwargs`), which POSTs ``<api_base>/messages``: its base is
    the versioned ``<host>/v1``. A host root saved without ``/v1`` is
    normalized to it. (LiteLLM's Anthropic route appends ``/v1/messages``
    itself; it is not used for this provider.)
    """
    if not config.api_base:
        return {}
    api_base = config.api_base
    prefix = _resolved_litellm_prefix(config)
    if prefix in {"ollama_chat", "anthropic"}:
        from clio_agent.providers.api_base import native_root  # noqa: PLC0415

        api_base = native_root(api_base) + "/v1"
    return {"api_base": api_base}


def _output_cap(config: LMProviderConfig) -> int | None:
    """The ``max_tokens`` to send, or ``None`` to send no cap.

    CLIO sends no output cap unless one is configured (``lm.max_tokens``). The
    Anthropic Messages API requires one, though, and DSPy's engine then fills in
    its own class default (16,384 tokens, thinking included), a cap nobody chose:
    long researcher replies were cut off (``finish_reason=length``) on
    claude-sonnet-5-5, whose real output limit is 128,000 (2026-11-14). For that
    API an unset cap is the model's discovered output limit instead. When no
    catalog knows the model, the engine's default applies and is logged.
    """
    if config.max_tokens:
        return config.max_tokens
    if _resolved_litellm_prefix(config) != "anthropic":
        return None
    from clio_agent.config import resolve_effective_max_tokens  # noqa: PLC0415
    from clio_agent.providers.handshake.sources import resolve_output_limit  # noqa: PLC0415

    limit = resolve_output_limit(config.model, "anthropic")
    if not limit:
        logger.warning(
            "output_cap_unknown provider=anthropic model=%s reason=no_catalog_output_limit "
            "detail=the Messages API requires max_tokens; the engine default applies",
            config.model,
        )
        return None
    return resolve_effective_max_tokens(
        user_max_tokens=0,
        provider_default=limit,
        output_limit=limit,
        context_window=getattr(config, "context_window", None),
    )


def _engine_kwargs(config: LMProviderConfig) -> dict[str, str]:
    """Pin the engine where DSPy's automatic choice would depend on the environment.

    The ``anthropic`` provider always runs on DSPy's native Messages engine,
    which streams extended thinking with the signatures Anthropic needs back
    across tool turns. Left on ``auto``, DSPy moves an ``anthropic/`` model to
    its LiteLLM engine whenever ``ANTHROPIC_BASE_URL`` or ``ANTHROPIC_API_BASE``
    is set in the process environment (a Claude Code gateway, for one). CLIO
    passes its own address, so that variable never chose the endpoint, only the
    engine; and the LiteLLM engine refuses streamed ``thinking_blocks``, which
    failed every thinking turn (2026-11-14). Pinned, a setting the native engine
    cannot carry is refused with a typed error instead of changing engines.
    """
    if _resolved_litellm_prefix(config) == "anthropic":
        return {"engine": "lm15"}
    return {}


def _resolve_model_name(config: LMProviderConfig) -> str:
    """Prefix the configured model id for litellm.

    - ``openai`` / ``anthropic``: native litellm prefix.
    - ``codex`` / ``claude_code``: route through registered CustomLLMs
      under provider-specific prefixes. ``codex``'s litellm-facing prefix is
      deliberately NOT "codex" -- see
      :data:`clio_agent.providers.codex.constants.LITELLM_PROVIDER`.
    - ``ollama``: LiteLLM's native ``ollama_chat/`` provider (see
      :func:`_connection_kwargs` for its api_base requirement).
    - everything else (lm_studio, argonne, vllm, …): treated as
      OpenAI-compatible by litellm, so we prefix with ``openai/``.

    ``config.model`` is always the provider's OWN model id (discovery takes
    it verbatim from the endpoint's ``/models``), and LiteLLM strips exactly
    one leading segment as its provider name. So the catalog prefix is
    always prepended and the id is never trimmed: a provider id that itself
    begins with the prefix (OpenRouter's ``openrouter/free`` router, a served
    ``openai/gpt-oss-120b``) must reach the wire intact. Trimming it sent
    ``"model": "free"`` to OpenRouter, which 404s every turn.
    """
    if not config.model.strip():
        raise ValueError(
            f"No model configured for LM provider {config.provider_id or config.provider!r}"
        )
    if config.provider == "codex":
        # Strip an already-litellm-prefixed value (a persisted config.model may
        # carry the direct prefix) before re-applying it.
        return f"{_CODEX_LITELLM_PREFIX}/{_codex_bare_model(config)}"  # the engine LM's model
    if config.provider == "claude_code":
        return f"claude_code/{_claude_code_bare_model(config)}"  # the engine LM's model
    if config.provider == "copilot":
        return f"copilot/{_copilot_bare_model(config)}"  # the engine LM's model
    return f"{_resolved_litellm_prefix(config)}/{config.model}"


def _is_argonne_sophia(config: LMProviderConfig) -> bool:
    """Retain the historical helper for callers that inspect ALCF endpoints."""

    parsed = urlparse(config.api_base)
    return config.provider == "argonne" and "/resource_server/sophia/" in parsed.path


def _resolve_lm_studio_model_if_needed(config: LMProviderConfig) -> None:
    """Fill a blank LM Studio model from the currently loaded model list."""
    # Resolve discovery through ``clio_agent.config`` (not the owning module) so the
    # ``clio_agent.config.list_lm_studio_models`` monkeypatch seam tests rely on is
    # honoured (config re-exports these from providers.lmstudio_discovery).
    from clio_agent.config import (  # noqa: PLC0415
        list_lm_studio_models,
        select_models_for_agents,
    )

    if config.provider == "lm_studio" and not config.model.strip():
        models = list_lm_studio_models(base_url=config.api_base)
        config.model, _ = select_models_for_agents(models)
