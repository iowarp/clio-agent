"""Authentication, catalog and handshake routes for individual LM providers."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from clio_agent.gact.local_server_store import saved_address_for_preset
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.provider_catalog import probe_api_key
from clio_agent.gact.provider_catalog_snapshot import invalidate_provider
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.routes.provider_auth import handle_auth_action
from clio_agent.gact.routes.provider_auth_copilot import (
    copilot_handshake_gate,
    copilot_readiness_async,
)
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo, LMProviderPreset
from clio_agent.policy.model_providers import require_provider
from clio_agent.providers.dependencies import (
    ProviderDependencyInstallError,
    ProviderExtraNotInstallableError,
    ensure_provider_support,
    provider_support_installable,
)
from clio_agent.providers.install_jobs import INSTALLS, InstallJob


def _install_failure_copy(provider_kind: str) -> tuple[str, str]:
    """Provider kind -> (typed error code, user-facing failure message).

    The install MECHANISM (:func:`ensure_provider_support`) is fully generic;
    only the copy shown on failure is provider-specific, and lives here next
    to the route that renders it.
    """
    from clio_agent.providers.argonne_auth import ARGONNE_INSTALL_FAILED_MESSAGE  # noqa: PLC0415
    from clio_agent.providers.claude_code_errors import (  # noqa: PLC0415
        CLAUDE_CODE_INSTALL_FAILED_MESSAGE,
    )
    from clio_agent.providers.copilot.errors import COPILOT_INSTALL_FAILED_MESSAGE  # noqa: PLC0415

    copy = {
        "argonne": ("argonne_install_failed", ARGONNE_INSTALL_FAILED_MESSAGE),
        "claude_code": ("claude_code_install_failed", CLAUDE_CODE_INSTALL_FAILED_MESSAGE),
        "copilot": ("copilot_install_failed", COPILOT_INSTALL_FAILED_MESSAGE),
    }
    return copy.get(
        provider_kind,
        ("provider_install_failed", f"CLIO could not install support for '{provider_kind}'."),
    )


_INSTALL_SUCCESS_INSTRUCTIONS: dict[str, str] = {
    "argonne": "ALCF sign-in support is installed. Check the provider to verify sign-in.",
    "claude_code": "Claude Code support is installed. Check the provider to verify sign-in.",
    "copilot": "GitHub Copilot support is installed. Sign in to GitHub to use Copilot.",
}

#: The job error of a provider whose extra declares no packages (the blocking POST's 405).
_NOTHING_TO_INSTALL = "provider_has_no_install"

Readiness = Callable[..., tuple[str, str, bool, str]]


def register_provider_catalog_routes(
    app: FastAPI,
    presets: list[LMProviderPreset],
    codex_readiness: Readiness,
    claude_code_readiness: Readiness,
) -> None:
    """Register provider auth, model listing, support install and checks."""

    _LM_PRESETS = presets
    _codex_readiness = codex_readiness
    _claude_code_readiness = claude_code_readiness

    # Saved local/self-hosted servers: registered here so the literal
    # ``/v1/providers/servers`` paths precede ``GET /v1/providers/{provider_id}``.
    from clio_agent.gact.routes.local_servers import register_local_server_routes  # noqa: PLC0415

    register_local_server_routes(app, presets)

    from clio_agent.gact.routes.provider_components import (  # noqa: PLC0415
        register_provider_component_routes,
    )

    register_provider_component_routes(app, presets)

    from clio_agent.gact.routes.provider_support import (  # noqa: PLC0415
        register_provider_support_routes,
    )

    register_provider_support_routes(app)

    from clio_agent.gact.routes.working_context import (  # noqa: PLC0415
        register_working_context_routes,
    )

    register_working_context_routes(app)

    @app.post("/v1/providers/{provider_id}/auth")
    async def auth_provider(provider_id: str, request: Request) -> dict[str, Any]:
        """The generic provider sign-in API (start/complete/status/logout/save_api_key/clear_api_key).

        start/complete/status/logout are dispatched by provider kind in
        :mod:`clio_agent.gact.routes.provider_auth` -- ALCF (Globus OAuth) and
        the direct Codex provider both go through this one interface.
        save_api_key/clear_api_key are generic across every `requires_api_key`
        preset (OpenAI, Anthropic, OpenRouter, ...): they set/clear the
        provider's own credential WITHOUT binding it as the active default,
        unlike PUT /v1/providers/lm. Any other combination gets a 405.
        """

        preset = next((p for p in _LM_PRESETS if p.id == provider_id), None)
        if preset is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"unknown provider: {provider_id}",
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )

        body = await json_body(request, route="POST /v1/providers/{provider_id}/auth")
        action = str(body.get("action", "start")).strip().lower()
        return await handle_auth_action(
            preset=preset, action=action, body=body, app=app, presets=_LM_PRESETS
        )

    @app.get("/v1/providers/{provider_id}/models")
    async def list_provider_models(provider_id: str, api_base: str = "") -> dict[str, Any]:
        """Read the startup catalog; explicit provider checks own live verification."""
        from clio_agent.gact.provider_catalog_snapshot import (  # noqa: PLC0415
            saved_server_preset,
        )
        from clio_agent.providers import model_discovery  # noqa: PLC0415
        from clio_agent.providers.handshake import (  # noqa: PLC0415
            HandshakeContext,
            run_handshake,
        )

        # provider_id names a preset's own id, never its wire KIND (#1418):
        # nine presets share kind "openai", so a kind-based fallback here
        # silently returned the FIRST such preset (by catalog order) rather
        # than the one actually configured. A saved custom server is its own
        # provider (``server-<slug>``), as in the catalog and a pinned conversation.
        preset = next((p for p in _LM_PRESETS if p.id == provider_id), None)
        if preset is None:
            preset = await run_off_loop(saved_server_preset, provider_id)
            if preset is not None:
                api_base = api_base or preset.api_base
        if preset is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"unknown provider: {provider_id}",
                        details={"available": sorted(p.id for p in _LM_PRESETS)},
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )

        require_provider(provider_id, at="provider_models")
        if preset.provider in {"codex", "claude_code", "copilot"}:
            _, message, verified, _ = (
                _codex_readiness()
                if preset.provider == "codex"
                else await copilot_readiness_async(app)
                if preset.provider == "copilot"
                else _claude_code_readiness()
            )
            try:
                overlay = await run_off_loop(
                    model_discovery.overlay_models_wire, preset.id, preset.provider
                )
            except model_discovery.OverlayMalformedError as exc:
                raise HTTPException(
                    status_code=500,
                    detail=ErrorEnvelope(
                        error=ErrorInfo(
                            error="overlay_malformed", message=str(exc), recoverable=True
                        )
                    ).model_dump(exclude_none=True),
                ) from exc
            if preset.provider == "claude_code":
                from clio_agent.providers.model_discovery.claude_code_catalog import (  # noqa: PLC0415
                    cached_claude_code_candidates,
                )

                candidates, catalog_error = cached_claude_code_candidates()
                if candidates is None or catalog_error:
                    return {
                        "models": [],
                        "source": "unavailable",
                        "error": catalog_error or "Claude Code model catalog has not loaded yet",
                    }
                verified_models = (
                    {row["id"]: row for row in (overlay or {}).get("models", [])}
                    if verified
                    else {}
                )
                models = [
                    {
                        **verified_models.get(row["id"], row),
                        "availability": (
                            "available" if row["id"] in verified_models else "candidate"
                        ),
                    }
                    for row in candidates
                ]
                default_model = str((overlay or {}).get("default_model") or "")
                if default_model not in verified_models or default_model not in {
                    row["id"] for row in candidates
                }:
                    default_model = ""
                return {
                    "models": models,
                    "source": "github_catalog",
                    "default_model": default_model,
                    **({"error": message} if not verified else {}),
                }
            if verified and overlay is not None:
                return overlay
            return {"models": [], "source": "unavailable", "error": message}

        ctx = HandshakeContext(
            provider_id=preset.id,
            provider_kind=preset.provider,
            # The address saved on Settings > Providers, when there is one.
            api_base=(
                api_base
                or await run_off_loop(saved_address_for_preset, preset.id)
                or preset.api_base
                or ""
            ),
            api_key=await probe_api_key(preset),
            auth_mode="passive",
            allow_external_sources=True,
        )
        report = await run_handshake(ctx)
        wire = report.models_wire()
        return wire

    @app.post("/v1/providers/{provider_id}/install")
    async def install_provider_support(provider_id: str, wait: bool = True) -> Any:
        """Install the optional runtime support a provider's own extra declares.

        Dispatched by provider KIND through :func:`ensure_provider_support` --
        one generic registry, never a per-provider branch here. The package
        spec it installs always comes from CLIO's own declared extras
        (never this request), runs with the active backend interpreter, and
        re-checking the provider afterward is the caller's job (the picker
        and Settings both re-run their check on a successful install).

        The install is a background job (:mod:`clio_agent.providers.install_jobs`)
        that survives the request: ``wait=false`` answers 202 with the job at
        once, and ``GET /v1/providers/{id}/install`` reads it from any view.
        A click while the provider's install runs joins that job, never a
        second install. The default ``wait=true`` keeps the original answer
        (200 with ``installed``, or the typed 503) for callers that block.
        """

        preset = next((p for p in _LM_PRESETS if p.id == provider_id), None)
        if preset is None:
            raise HTTPException(status_code=404, detail=f"unknown provider: {provider_id}")
        if not provider_support_installable(preset.provider):
            raise HTTPException(
                status_code=405,
                detail=f"provider '{provider_id}' has no installable runtime support",
            )

        def _failure_copy(exc: BaseException) -> tuple[str, str]:
            if isinstance(exc, ProviderExtraNotInstallableError):
                return _NOTHING_TO_INSTALL, f"{preset.label} has no installable runtime support."
            if isinstance(exc, ProviderDependencyInstallError):
                return _install_failure_copy(preset.provider)
            return "provider_install_crashed", f"CLIO could not install {preset.label}: {exc}"

        def _finished(job: InstallJob) -> None:
            invalidate_provider(app, preset.id)

        job, _started = INSTALLS.start(
            preset.id,
            preset.provider,
            lambda: ensure_provider_support(preset.provider),
            success_instructions=_INSTALL_SUCCESS_INSTRUCTIONS.get(
                preset.provider, "Support is installed. Check the provider to verify sign-in."
            ),
            failure_copy=_failure_copy,
            on_finish=_finished,
        )
        if not wait:
            return JSONResponse(status_code=202, content=job.to_wire())

        await job.wait_async()
        if job.error_code == _NOTHING_TO_INSTALL:
            raise HTTPException(
                status_code=405,
                detail=f"provider '{provider_id}' has no installable runtime support",
            )
        if job.state == "failed":
            raise HTTPException(
                status_code=503,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error=job.error_code,
                        message=job.error,
                        details={"diagnostic": job.diagnostic},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        return {
            "provider_id": preset.id,
            "installed": job.installed,
            "instructions": job.instructions,
        }

    @app.get("/v1/providers/{provider_id}/install")
    async def provider_install_job(provider_id: str) -> dict[str, Any]:
        """The provider's latest support install job: running, done or failed."""
        preset = next((p for p in _LM_PRESETS if p.id == provider_id), None)
        if preset is None:
            raise HTTPException(status_code=404, detail=f"unknown provider: {provider_id}")
        job = INSTALLS.job(preset.id)
        if job is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="provider_install_not_found",
                        message=f"no support install has run for {provider_id}",
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        return job.to_wire()

    @app.get("/v1/providers/{provider_id}/handshake")
    async def provider_handshake(
        provider_id: str, api_base: str = "", refresh: bool = False
    ) -> dict[str, Any]:
        """Async provider handshake: connectivity + auth + per-model config.

        Report-only (no runtime mutation). Runs the per-provider handshake and
        returns the discovered context windows, reasoning/tool capabilities and
        provenance alongside the legacy model list (``HandshakeReport.models_wire`` shape).
        Cached for the handshake TTL; ``refresh=true`` forces a re-probe. Argonne
        resolves its own stored token (passive, never interactive).
        """
        from clio_agent.providers import model_discovery  # noqa: PLC0415
        from clio_agent.providers.handshake import (  # noqa: PLC0415
            HandshakeContext,
            run_handshake,
        )

        # provider_id names a preset's own id, never its wire KIND (#1418) --
        # see the matching comment on list_provider_models above.
        preset = next((p for p in _LM_PRESETS if p.id == provider_id), None)
        if preset is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"unknown provider: {provider_id}",
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        require_provider(provider_id, at="handshake")
        if refresh:
            # An explicit check is new evidence: the catalog snapshot must not keep
            # serving what the provider looked like before it.
            invalidate_provider(app, preset.id)
        if preset.provider == "codex":
            status, message, verified, _ = _codex_readiness()
            if refresh and status in {"auth_check_required", "ready"}:
                from clio_agent.providers.catalog import get_provider  # noqa: PLC0415
                from clio_agent.providers.codex.errors import (  # noqa: PLC0415
                    CODEX_AUTHENTICATION_ERROR_MESSAGE,
                    contains_codex_authentication_error,
                )

                provider = get_provider(preset.id)
                results = (
                    await model_discovery.refresh_all(presets=[provider])
                    if provider is not None
                    else []
                )
                result = results[0] if results else {}
                failure = str(result.get("failed_reason") or "")
                if failure:
                    auth_failure = contains_codex_authentication_error(failure)
                    return {
                        "models": [],
                        "source": "unavailable",
                        "error": (CODEX_AUTHENTICATION_ERROR_MESSAGE if auth_failure else failure),
                        "connectivity": "ok" if auth_failure else "unreachable",
                        "auth": "rejected" if auth_failure else "deferred",
                        "latency_ms": None,
                        "generated_at": str(result.get("generated_at") or ""),
                    }
                status, message, verified, _ = _codex_readiness(ignore_startup=True)
            if not verified:
                return {
                    "models": [],
                    "source": "unavailable",
                    "error": message,
                    "connectivity": "skipped",
                    "auth": "missing" if status == "auth_required" else "deferred",
                    "latency_ms": None,
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                }
        if preset.provider == "claude_code":
            status, message, verified, _ = _claude_code_readiness()
            if refresh:
                from clio_agent.providers.catalog import get_provider  # noqa: PLC0415
                from clio_agent.providers.claude_code_errors import (  # noqa: PLC0415
                    CLAUDE_CODE_INSTALL_FAILED_MESSAGE,
                    contains_claude_code_dependency_error,
                )

                provider = get_provider(preset.id)
                results = (
                    await model_discovery.refresh_all(presets=[provider])
                    if provider is not None
                    else []
                )
                result = results[0] if results else {}
                failure = str(result.get("failed_reason") or "")
                if failure:
                    return {
                        "models": [],
                        "source": "unavailable",
                        "error": (
                            CLAUDE_CODE_INSTALL_FAILED_MESSAGE
                            if contains_claude_code_dependency_error(failure)
                            else failure
                        ),
                        "connectivity": "unreachable",
                        "auth": "deferred",
                        "latency_ms": None,
                        "generated_at": str(result.get("generated_at") or ""),
                    }
                status, message, verified, _ = _claude_code_readiness(ignore_startup=True)
            if not verified:
                return {
                    "models": [],
                    "source": "unavailable",
                    "error": message,
                    "connectivity": "unreachable" if status == "install_required" else "skipped",
                    "auth": "missing" if status == "install_required" else "deferred",
                    "latency_ms": None,
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                }
        if preset.provider == "copilot":
            unverified = await copilot_handshake_gate(app, preset, refresh=refresh)
            if unverified is not None:
                return unverified
        ctx = HandshakeContext(
            provider_id=preset.id,
            provider_kind=preset.provider,
            # The address saved on Settings > Providers, when there is one.
            api_base=(
                api_base
                or await run_off_loop(saved_address_for_preset, preset.id)
                or preset.api_base
                or ""
            ),
            api_key=await probe_api_key(preset),
            auth_mode="passive",
            allow_external_sources=True,
        )
        report = await run_handshake(ctx, force=refresh)
        out = report.models_wire()
        out["connectivity"] = report.connectivity.value
        out["auth"] = report.auth.value
        out["latency_ms"] = report.latency_ms
        out["generated_at"] = report.generated_at
        return out
