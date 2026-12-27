"""Per-provider async handshake protocol.

A handshake answers, for one provider: can I reach + authenticate, what models
does it serve, and what is each model's real config (context window, reasoning/
tool capabilities). Results feed clio's runtime config (``max_tokens`` sizing,
LM Studio load-sizing, capability decisions) and surface in ``/v1/health`` and
the model picker.

Public API:
    run_handshake(ctx)            -> HandshakeReport   (async, cached)
    run_handshake_sync(ctx)       -> HandshakeReport   (sync bridge for config.py)
    get_handshake_for(kind)       -> ProviderHandshake (registry-keyed dispatch)
    handshake_mcp_servers(specs)  -> list[MCPServerReport]  (the +MCP scope)
    resolve_context(id, kind)     -> (window, source)  (the context-source factory)
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from clio_agent.providers.handshake import cache
from clio_agent.providers.handshake.base import (
    ConnectivityResult,
    DiscoveryAuthRejected,
    HandshakeContext,
    ProviderHandshake,
)
from clio_agent.providers.handshake.model import (
    AuthState,
    ConnectivityState,
    DiscoveredModel,
    HandshakeReport,
)
from clio_agent.runtime.fresh_loop import run_in_new_loop

__all__ = [
    "ProviderHandshake",
    "HandshakeContext",
    "ConnectivityResult",
    "DiscoveryAuthRejected",
    "HandshakeReport",
    "DiscoveredModel",
    "ConnectivityState",
    "AuthState",
    "MCPServerReport",
    "CodexCatalogHandshake",
    "CliCatalogHandshake",
    "ClaudeCodeCatalogHandshake",
    "CopilotCatalogHandshake",
    "NoOpHandshake",
    "handshake_mcp_servers",
    "resolve_context",
    "get_handshake_for",
    "request_handshake_shutdown",
    "reset_handshake_shutdown",
    "run_handshake",
    "run_handshake_sync",
]

_HANDSHAKE_SHUTDOWN_LOCK = threading.Lock()
_HANDSHAKE_SHUTDOWN_REQUESTED = False
_ACTIVE_HANDSHAKES: set[asyncio.Task[HandshakeReport]] = set()


def reset_handshake_shutdown() -> None:
    """Allow provider handshakes for a newly starting server lifecycle."""
    global _HANDSHAKE_SHUTDOWN_REQUESTED
    with _HANDSHAKE_SHUTDOWN_LOCK:
        _HANDSHAKE_SHUTDOWN_REQUESTED = False


def request_handshake_shutdown() -> int:
    """Cancel in-flight provider handshakes so managed shutdown does not wait on probes."""
    global _HANDSHAKE_SHUTDOWN_REQUESTED
    with _HANDSHAKE_SHUTDOWN_LOCK:
        _HANDSHAKE_SHUTDOWN_REQUESTED = True
        tasks = list(_ACTIVE_HANDSHAKES)
    cancelled = 0
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None
    for task in tasks:
        if task.done():
            continue
        try:
            loop = task.get_loop()
            if running_loop is loop:
                task.cancel()
            else:
                loop.call_soon_threadsafe(task.cancel)
            cancelled += 1
        except RuntimeError:
            pass
    return cancelled


def _shutdown_report(ctx: HandshakeContext) -> HandshakeReport:
    return HandshakeReport(
        provider_id=ctx.provider_id,
        provider_kind=ctx.provider_kind,
        api_base=ctx.api_base,
        connectivity=ConnectivityState.UNREACHABLE,
        auth=AuthState.MISSING,
        error="server_shutting_down: Server is shutting down.",
        error_code="server_shutting_down",
    )


# Lazy module/attribute lookup keeps cold-boot imports off heavy provider SDKs
# (e.g. argonne/globus_sdk) until a handshake for that provider actually runs.
_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "ArgonneHandshake": ("clio_agent.providers.handshake.argonne", "ArgonneHandshake"),
    "ClaudeCodeCatalogHandshake": (
        "clio_agent.providers.handshake.cli_catalog",
        "ClaudeCodeCatalogHandshake",
    ),
    "CliCatalogHandshake": ("clio_agent.providers.handshake.cli_catalog", "CliCatalogHandshake"),
    "CodexCatalogHandshake": (
        "clio_agent.providers.handshake.cli_catalog",
        "CodexCatalogHandshake",
    ),
    "CopilotCatalogHandshake": (
        "clio_agent.providers.handshake.cli_catalog",
        "CopilotCatalogHandshake",
    ),
    "LMStudioHandshake": ("clio_agent.providers.handshake.lmstudio", "LMStudioHandshake"),
    "MCPServerReport": ("clio_agent.providers.handshake.mcp", "MCPServerReport"),
    "handshake_mcp_servers": ("clio_agent.providers.handshake.mcp", "handshake_mcp_servers"),
    "NoOpHandshake": ("clio_agent.providers.handshake.noop", "NoOpHandshake"),
    "OllamaHandshake": ("clio_agent.providers.handshake.ollama", "OllamaHandshake"),
    "OpenAICompatHandshake": (
        "clio_agent.providers.handshake.openai_compat",
        "OpenAICompatHandshake",
    ),
    "resolve_context": ("clio_agent.providers.handshake.sources", "resolve_context"),
}

_KIND_TO_EXPORT: dict[str, str] = {
    "argonne": "ArgonneHandshake",
    "lm_studio": "LMStudioHandshake",
    "openai": "OpenAICompatHandshake",
    "anthropic": "OpenAICompatHandshake",
    "ollama": "OllamaHandshake",
    "vllm": "OpenAICompatHandshake",
    "openrouter": "OpenAICompatHandshake",
    "codex": "CodexCatalogHandshake",
    "claude_code": "ClaudeCodeCatalogHandshake",
    "copilot": "CopilotCatalogHandshake",
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib  # noqa: PLC0415

    module_name, attr_name = target
    value = getattr(importlib.import_module(module_name), attr_name)
    globals()[name] = value
    return value


def get_handshake_for(provider_kind: str, provider: Any = None) -> ProviderHandshake:
    """Return the handshake for a ``provider_kind`` (defaults to OpenAI-compatible)."""
    export_name = _KIND_TO_EXPORT.get(provider_kind, "OpenAICompatHandshake")
    cls = __getattr__(export_name)
    return cls(provider)


async def run_handshake(
    ctx: HandshakeContext,
    *,
    provider: Any = None,
    force: bool = False,
    ttl_s: float = cache.DEFAULT_TTL_S,
) -> HandshakeReport:
    """Run (or return a cached) handshake for ``ctx``. Never raises.

    On a fresh (non-cached) run, live-discovered limits are recorded into the local
    model-limits DB (and disagreements logged), so the cascade learns over time.

    ``provider`` defaults to the registry row for ``ctx.provider_id``: the
    handshake resolves its endpoint DIALECT from that row's ``litellm_prefix``
    (``provider_kind`` alone collapses OpenRouter, a self-hosted vLLM server and
    every cloud OpenAI-compatible API onto ``"openai"``). Without it an
    OpenRouter probe fetched the default text-only listing (458 of 628 models)
    and never ran the OpenRouter adapter. A custom endpoint with no registry row
    keeps ``None`` and resolves from its kind, as before.
    """
    if _HANDSHAKE_SHUTDOWN_REQUESTED:
        return _shutdown_report(ctx)
    key = cache.cache_key(ctx.provider_id, ctx.api_base)
    if not force:
        hit = cache.get_cached(key, ttl_s=ttl_s)
        if hit is not None:
            return hit
    if provider is None:
        from clio_agent.providers.catalog import get_provider  # noqa: PLC0415

        provider = get_provider(ctx.provider_id)
    handshake = get_handshake_for(ctx.provider_kind, provider)

    async def _run_and_record() -> HandshakeReport:
        report = await handshake.handshake(ctx)
        from clio_agent.providers.handshake.sources import db  # noqa: PLC0415

        await asyncio.to_thread(db.record_report, report)
        return report

    task = asyncio.create_task(_run_and_record())
    with _HANDSHAKE_SHUTDOWN_LOCK:
        if _HANDSHAKE_SHUTDOWN_REQUESTED:
            task.cancel()
        else:
            _ACTIVE_HANDSHAKES.add(task)
    try:
        report = await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if _HANDSHAKE_SHUTDOWN_REQUESTED and (current is None or current.cancelling() == 0):
            return _shutdown_report(ctx)
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        raise
    finally:
        with _HANDSHAKE_SHUTDOWN_LOCK:
            _ACTIVE_HANDSHAKES.discard(task)

    if not _HANDSHAKE_SHUTDOWN_REQUESTED:
        cache.put_cached(key, report)
    return report


def run_handshake_sync(
    ctx: HandshakeContext,
    *,
    provider: Any = None,
    force: bool = False,
    ttl_s: float = cache.DEFAULT_TTL_S,
) -> HandshakeReport:
    """Synchronous wrapper for callers without an event loop (e.g. ``config.py``).

    Uses the established asyncio.run-or-threadpool bridge (mirrors
    ``runtime.status._list_gateway_capabilities``) so it is safe whether or not
    an event loop is already running on the calling thread.
    """
    import asyncio  # noqa: PLC0415
    import concurrent.futures  # noqa: PLC0415

    async def _go() -> HandshakeReport:
        return await run_handshake(ctx, provider=provider, force=force, ttl_s=ttl_s)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return run_in_new_loop(_go())
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: run_in_new_loop(_go())).result()
