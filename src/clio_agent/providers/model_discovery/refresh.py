"""The refresh action: every configured provider, concurrently, deadline-bounded
(iowarp/clio-agent#1211). Also the ``refresh_provider_models`` agent tool
(#1211 review R6, expert-pool-primary doctrine)."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from clio_agent.policy.model_providers import provider_refusal
from clio_agent.providers.catalog import Provider, iter_providers
from clio_agent.providers.handshake.base import describe_exception
from clio_agent.providers.model_discovery.claude_code import (
    ClaudeCodeCLIUnavailableError,
    discover_claude_code,
)
from clio_agent.providers.model_discovery.codex import discover_codex
from clio_agent.providers.model_discovery.copilot import discover_copilot_async
from clio_agent.providers.model_discovery.http import discover_http
from clio_agent.providers.model_discovery.overlay import (
    OverlayMalformedError,
    ProviderDiscoveryResult,
    record_refresh,
    resolve_cloud_api_key,
)
from clio_agent.runtime.fresh_loop import run_in_new_loop

logger = logging.getLogger(__name__)

#: Hard per-provider wall-clock cap for one ``refresh_all`` probe coroutine
#: (#1211 review R2/R3) — bounds the WHOLE refresh action's wall-clock (providers
#: run concurrently) regardless of a wedged subprocess or a slow network path.
REFRESH_PER_PROVIDER_DEADLINE_S = 90.0


async def refresh_subscription_catalogs_at_startup(
    *,
    on_provider_ready: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> None:
    """Populate the subscription catalogs (Codex, Claude Code, Copilot) once, off boot.

    Runs subscription provider probes concurrently with online catalog fetches so
    Copilot readiness and first-chat auto-defaulting never wait on GitHub raw
    catalog downloads or unrelated providers.
    """

    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415
    from clio_agent.providers.model_discovery.claude_code_catalog import (  # noqa: PLC0415
        ClaudeCodeCatalogError,
        refresh_claude_code_candidates,
    )

    presets = [
        preset
        for provider_id in ("copilot", "codex", "claude_code")
        if (preset := get_provider(provider_id)) is not None and is_provider_configured(preset)
    ]

    async def _run_online() -> None:
        await asyncio.to_thread(refresh_online_catalogs)
        if not any(preset.provider_kind == "claude_code" for preset in presets):
            try:
                await asyncio.to_thread(refresh_claude_code_candidates)
            except ClaudeCodeCatalogError as exc:
                logger.warning("Claude Code model catalog unavailable at startup: %s", exc)

    async def _run_presets() -> None:
        if not presets:
            return
        results = await refresh_all(
            presets=presets,
            ensure_support=False,
            on_result=on_provider_ready,
        )
        for result in results:
            if failure := result.get("failed_reason"):
                logger.warning(
                    "%s model discovery failed at startup: %s", result["provider"], failure
                )

    await asyncio.gather(_run_presets(), _run_online())


_ONLINE_CATALOG_WARM_LOCK = threading.Lock()
_ONLINE_CATALOG_WARMING = False


def ensure_online_catalogs_warming() -> None:
    """Start at most one background thread to populate cold online catalog disk caches."""
    global _ONLINE_CATALOG_WARMING  # noqa: PLW0603
    with _ONLINE_CATALOG_WARM_LOCK:
        if _ONLINE_CATALOG_WARMING:
            return
        _ONLINE_CATALOG_WARMING = True

    def _run() -> None:
        global _ONLINE_CATALOG_WARMING  # noqa: PLW0603
        try:
            refresh_online_catalogs()
        except Exception:  # noqa: BLE001 - best-effort background warmup
            logger.debug("background online catalog warmup failed", exc_info=True)
        finally:
            with _ONLINE_CATALOG_WARM_LOCK:
                _ONLINE_CATALOG_WARMING = False

    threading.Thread(target=_run, name="clio-online-catalog-warm", daemon=True).start()


def refresh_online_catalogs() -> dict[str, str]:
    """Fetch the online catalogs that hot paths read offline; return ``{name: failure}``.

    Model lookups read these catalogs' disk caches only (never the network on a
    hot path), so this startup fetch is what makes a fresh install learn them:
    CLIO's own ``model-overlay`` and ``model-limits`` (raw GitHub), models.dev,
    and the LiteLLM community cost map. A fetch inside the TTL is a no-op. A
    failure keeps the previous disk copy (typed stale); with none, CLIO's own
    catalogs are in the typed ``catalog_unavailable_offline`` state (never a
    packaged CLIO copy), while LiteLLM falls back to its own wheel-packaged map.
    """
    from clio_agent.providers.fetched_catalog import FetchedCatalogUnavailable  # noqa: PLC0415
    from clio_agent.providers.handshake.sources import db as model_limits_db  # noqa: PLC0415
    from clio_agent.providers.handshake.sources import (  # noqa: PLC0415
        litellm_catalog,
        models_dev,
    )
    from clio_agent.providers.model_discovery.model_overlay_catalog import (  # noqa: PLC0415
        ModelOverlayCatalogError,
        load_model_overlay_catalog,
    )

    def _fetch_overlay() -> tuple[str, str | None]:
        try:
            load_model_overlay_catalog()
            return ("model-overlay", None)
        except ModelOverlayCatalogError as exc:
            return ("model-overlay", str(exc))

    def _fetch_limits() -> tuple[str, str | None]:
        return ("model-limits", model_limits_db.refresh_model_limits_seed())

    def _fetch_models_dev() -> tuple[str, str | None]:
        try:
            models_dev.refresh_models_dev_cache()
            return ("models-dev", None)
        except FetchedCatalogUnavailable as exc:
            return ("models-dev", str(exc))

    def _fetch_litellm() -> tuple[str, str | None]:
        try:
            # Disk only: hot paths read the disk cache; nothing at startup needs the parsed
            # map (~10 MB resident), so the first real lookup loads and memoises it.
            litellm_catalog._catalog().refresh_disk_cache()
            return ("litellm-model-cost-map", None)
        except FetchedCatalogUnavailable as exc:
            return ("litellm-model-cost-map", str(exc))

    failures: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="clio-catalog") as pool:
        futs = [
            pool.submit(fn)
            for fn in (_fetch_overlay, _fetch_limits, _fetch_models_dev, _fetch_litellm)
        ]
        for fut in futs:
            name, failure = fut.result()
            if failure:
                failures[name] = failure
    for name, failure in failures.items():
        logger.warning("online catalog unavailable at startup name=%s: %s", name, failure)
    return failures


def is_provider_configured(preset: Provider) -> bool:
    """Whether ``preset`` has usable auth/binary presence to attempt a refresh probe.

    A cheap, LOCAL check (no network, no subprocess) — distinct from the probe
    itself, which is what actually determines whether the provider answers.
    Filters :func:`refresh_all`'s default scan so an explicit refresh doesn't
    spend its (bounded) wall-clock on providers nobody has set up:

    * codex: a stored, signed-in Codex credential must exist.
    * copilot: the Copilot SDK is installed and CLIO is signed in to GitHub.
    * claude_code: the Claude Agent SDK and its bundled CLI must be installed.
    * argonne: a stored Globus token must exist.
    * a host-credential provider (Vertex AI, Bedrock): its credential chain must
      resolve on this computer (``providers.host_credentials``).
    * any other ``requires_api_key`` kind: its resolved API key must be non-empty.
    * local/no-auth kinds (lm_studio, ollama, local vLLM): always configured —
      the probe itself (a live connect attempt) is what tells you whether the
      local server is actually running.
    """
    if preset.provider_kind == "codex":
        from clio_agent.providers.codex.oauth import direct_signed_in  # noqa: PLC0415

        return direct_signed_in()
    if preset.provider_kind == "copilot":
        import importlib.util  # noqa: PLC0415

        if importlib.util.find_spec("copilot") is None:
            return False
        from clio_agent.providers.copilot.auth import signed_in  # noqa: PLC0415

        return signed_in()
    if preset.provider_kind == "claude_code":
        import importlib.util  # noqa: PLC0415

        if importlib.util.find_spec("claude_agent_sdk") is None:
            return False
        from clio_agent.providers.model_discovery.claude_code import (  # noqa: PLC0415
            _resolve_claude_binary,
        )

        try:
            _resolve_claude_binary()
            return True
        except ClaudeCodeCLIUnavailableError:
            return False
    if preset.provider_kind == "argonne":
        try:
            from clio_agent.providers import argonne_auth  # noqa: PLC0415

            return argonne_auth.tokens_exist()
        except Exception:  # noqa: BLE001 - argonne unavailability means "not configured"
            return False
    if preset.host_credentials:
        from clio_agent.providers import host_credentials  # noqa: PLC0415

        return host_credentials.present(preset.host_credentials)
    if preset.requires_api_key:
        # provider_id, not provider_kind (Part 3): kind-keyed resolution would
        # give a same-kind sibling's env var to a provider with its own.
        return bool(resolve_cloud_api_key(preset.id))
    return True


async def refresh_all(
    presets: list[Provider] | None = None,
    *,
    only_configured: bool = True,
    ensure_support: bool = True,
    on_result: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> list[dict[str, Any]]:
    """Probe providers concurrently; merge each result into the overlay.

    ``presets=None`` (the default, driven by ``POST /v1/providers/models/refresh``
    with no body) scans the full catalog and — when ``only_configured`` — filters
    to :func:`is_provider_configured` providers only (#1211 review R2): a refresh
    doesn't spend its bounded wall-clock probing providers nobody has set up. An
    EXPLICIT ``presets`` list (the route's optional ``{"providers": [...]}`` body,
    #1211 review R3) is honored verbatim, un-filtered — the caller named exactly
    what they want probed.

    Runs one discovery coroutine per preset (the backend's live model list for codex, the
    maintained GitHub catalog plus one CLI sign-in check for claude_code, the
    live handshake for everything else) via ``asyncio.gather`` so wall-clock
    is bounded by the SLOWEST single provider, not their sum. Each provider's
    coroutine is ADDITIONALLY capped at :data:`REFRESH_PER_PROVIDER_DEADLINE_S`
    (#1211 review R2/R3) — a wedged subprocess or a hung network call can never
    block the whole refresh past that ceiling; the record still gets a typed
    ``failed_reason`` for that provider, others unaffected. A crash inside one
    provider's coroutine (the ``discover_*`` functions are designed to never
    raise, but a defensive backstop) is caught the same way.

    ``record_refresh`` failures (a rare :class:`OverlayMalformedError`, e.g. a
    concurrent external write) are caught PER PROVIDER (#1211 review N2) so one
    provider's write failure never discards the other providers' already-recorded
    results.
    """
    all_presets = list(presets) if presets is not None else list(iter_providers())
    if presets is None and only_configured:
        all_presets = [
            p for p in all_presets if provider_refusal(p.id) is None and is_provider_configured(p)
        ]

    explicit_presets = presets is not None

    async def _discover(preset: Provider) -> ProviderDiscoveryResult:
        if preset.provider_kind == "codex":
            return await asyncio.to_thread(discover_codex)
        if preset.provider_kind == "copilot":
            if explicit_presets and ensure_support:
                from clio_agent.providers.dependencies import (  # noqa: PLC0415
                    ensure_copilot_support,
                )

                await asyncio.to_thread(ensure_copilot_support)
            return await discover_copilot_async()
        if preset.provider_kind == "claude_code":
            if explicit_presets and ensure_support:
                from clio_agent.providers.dependencies import (  # noqa: PLC0415
                    ensure_claude_code_support,
                )

                await asyncio.to_thread(ensure_claude_code_support)
            return await asyncio.to_thread(discover_claude_code)
        return await discover_http(preset, api_key=resolve_cloud_api_key(preset.id))

    async def _one(preset: Provider) -> ProviderDiscoveryResult:
        if (refusal := provider_refusal(preset.id)) is not None:  # never contacted
            return ProviderDiscoveryResult(
                provider=preset.id, discovered=[], source="error", failed_reason=str(refusal)
            )
        try:
            return await asyncio.wait_for(
                _discover(preset), timeout=REFRESH_PER_PROVIDER_DEADLINE_S
            )
        except TimeoutError:
            return ProviderDiscoveryResult(
                provider=preset.id,
                discovered=[],
                source="error",
                failed_reason=f"refresh timed out after {REFRESH_PER_PROVIDER_DEADLINE_S}s",
            )
        except Exception as exc:  # noqa: BLE001 - one provider's crash must not sink the refresh
            reason = describe_exception(exc)
            logger.warning("model discovery crashed for provider=%s: %s", preset.id, reason)
            return ProviderDiscoveryResult(
                provider=preset.id,
                discovered=[],
                source="error",
                failed_reason=f"discovery crashed: {reason}",
            )

    recorded: list[dict[str, Any]] = []
    tasks = [asyncio.create_task(_one(p)) for p in all_presets]
    try:
        for fut in asyncio.as_completed(tasks):
            r = await fut
            try:
                rec = record_refresh(r)
            except OverlayMalformedError as exc:
                reason = describe_exception(exc)
                logger.warning(
                    "record_refresh failed for provider=%s: overlay malformed: %s",
                    r.provider,
                    reason,
                )
                rec = {
                    "provider": r.provider,
                    "discovered": [],
                    "source": r.source,
                    "default_model": "",
                    "generated_at": r.generated_at,
                    "added": [],
                    "removed": [],
                    "unchanged": [],
                    "failed_reason": f"overlay_malformed: {reason}",
                }
            recorded.append(rec)
            if on_result is not None and not rec.get("failed_reason"):
                try:
                    await on_result(rec)
                except Exception:  # noqa: BLE001 - callback failure must not abort other providers
                    logger.exception(
                        "provider_refresh_callback_failed provider=%s", rec.get("provider", "")
                    )
    finally:
        pending = [t for t in tasks if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    return recorded


def refresh_all_sync(
    presets: list[Provider] | None = None, *, only_configured: bool = True
) -> list[dict[str, Any]]:
    """Synchronous bridge for :func:`refresh_all` (mirrors ``handshake.run_handshake_sync``).

    Uses the established asyncio.run-or-threadpool bridge so it is safe whether
    or not an event loop is already running on the calling thread — the shape a
    ``dspy.Tool`` callable (a plain sync function) needs.
    """
    import concurrent.futures  # noqa: PLC0415

    async def _go() -> list[dict[str, Any]]:
        return await refresh_all(presets, only_configured=only_configured)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return run_in_new_loop(_go())
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: run_in_new_loop(_go())).result()


def build_refresh_provider_models_tool() -> Any:
    """Build the ``refresh_provider_models`` dspy.Tool (#1211 review R6).

    The sanctioned, in-band way for an expert to trigger a model-catalog
    refresh — no guessing at the server's own loopback port with a shell
    ``curl`` (the expert-pool-primary doctrine: a capability gets a real tool,
    not an instruction to reach for a generic escape hatch). Returns the SAME
    typed per-provider rows ``POST /v1/providers/models/refresh`` does
    (``provider``/``discovered``/``source``/``default_model``/``added``/
    ``removed``/``unchanged``/``failed_reason``/``rejected``), so the
    ``/update-models`` skill's report-the-delta instruction applies unchanged
    whether the caller went through the route or this tool.
    """
    from clio_agent.gact.agents.tool_instrumentation import native_tool  # noqa: PLC0415

    def refresh_provider_models() -> dict[str, Any]:
        """Refresh the LM provider model catalogs against each account's real
        current state (codex's live backend model list, claude_code's maintained
        catalog plus a CLI sign-in check, every configured HTTP backend's live
        models endpoint) and report what changed. Returns
        ``{"results": [{"provider", "discovered", "source", "default_model",
        "added", "removed", "unchanged", "failed_reason"?, "rejected"?}, ...]}``
        — one row per configured provider. A provider whose probe failed keeps
        its previous list (never silently cleared) and carries a typed
        ``failed_reason``."""

        return {"results": refresh_all_sync()}

    return native_tool(
        refresh_provider_models,
        name="refresh_provider_models",
        presentation="model_catalog",
        domain="providers",
        desc=refresh_provider_models.__doc__,
        title="Refresh Provider Models",
        args={},
    )


__all__ = [
    "REFRESH_PER_PROVIDER_DEADLINE_S",
    "build_refresh_provider_models_tool",
    "is_provider_configured",
    "refresh_all",
    "refresh_all_sync",
    "refresh_online_catalogs",
    "refresh_subscription_catalogs_at_startup",
]
