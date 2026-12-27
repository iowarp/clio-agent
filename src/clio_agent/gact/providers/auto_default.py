"""Auto-select a default LM provider on a fresh home once startup discovery finds one Ready.

An untouched install has no explicit ``lm.provider`` in ``config.yaml``. Without a
default, a queued first message sits waiting for a manual model pick even when a
subscription provider (Copilot, Codex, or Claude Code) is already signed in and
verified with live models. This module runs once after startup catalog discovery:
if no provider is configured yet, it selects the first Ready provider's recommended
model, persists the choice into ``config.yaml`` (so the person can still change it
at any time), and publishes ``lm.provider.changed``.

"Unconfigured" means the person has chosen nothing anywhere. A model picked in the
composer lives on the session and in the session defaults, not in ``config.yaml``,
and the agent bound for it has no ``app.state.lm_config``. Those homes are
configured: the default is never applied over them, and never while a provider's
support is being restored (its readiness is transient, not a verdict).
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
from typing import TYPE_CHECKING, cast

from clio_agent.policy.model_providers import PROVIDER_NOT_ALLOWED, provider_refusal

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.arc.memory import ARCMemory
    from clio_agent.providers.catalog_types import ProviderKind

logger = logging.getLogger(__name__)

#: Priority order when multiple subscription providers are Ready on a fresh home.
_AUTO_DEFAULT_ORDER: tuple[str, ...] = ("copilot", "codex", "claude_code")


def _ready_model_for(app: "FastAPI", provider_id: str) -> str:
    """Return the verified recommended model for ``provider_id``, or ``""`` if not Ready."""
    from clio_agent.providers import model_discovery  # noqa: PLC0415

    if provider_id == "copilot":
        from clio_agent.gact.routes.provider_auth_copilot import copilot_readiness  # noqa: PLC0415

        status, _msg, verified, default_model = copilot_readiness(app, ignore_startup=True)
        if status != "ready" or not verified:
            return ""
        return default_model or _first_overlay_model("copilot")
    if provider_id == "codex":
        from clio_agent.providers.codex.oauth import direct_signed_in  # noqa: PLC0415

        if not direct_signed_in():
            return ""
        try:
            overlay = model_discovery.overlay_models_wire("codex", "codex")
        except model_discovery.OverlayMalformedError:
            return ""
        if not overlay or not overlay.get("models") or overlay.get("staleness"):
            return ""
        return str(overlay.get("default_model") or "") or _first_overlay_model("codex")
    if provider_id == "claude_code":
        if importlib.util.find_spec("claude_agent_sdk") is None:
            return ""
        from clio_agent.gact.claude_code_auth_reprobe import (  # noqa: PLC0415
            claude_code_overlay_verified,
        )

        verified, default_model, malformed = claude_code_overlay_verified()
        if malformed or not verified:
            return ""
        return default_model or _first_overlay_model("claude_code")
    return ""


def _first_overlay_model(provider_id: str) -> str:
    from clio_agent.providers import model_discovery  # noqa: PLC0415

    try:
        overlay = model_discovery.overlay_models_wire(provider_id, provider_id)
    except model_discovery.OverlayMalformedError:
        return ""
    models = overlay.get("models") if isinstance(overlay, dict) else None
    if not models:
        return ""
    first = models[0]
    if isinstance(first, dict):
        return str(first.get("id") or first.get("model") or "").strip()
    return str(first).strip()


#: Typed reasons the default is not applied (logged as ``auto_default_lm_skipped``).
AUTO_DEFAULT_SKIP_AGENT_BOUND = "agent_bound_for_person_choice"
AUTO_DEFAULT_SKIP_SESSION_DEFAULTS = "session_defaults_model_selected"
AUTO_DEFAULT_SKIP_SESSION_MODEL = "session_model_selected"
AUTO_DEFAULT_SKIP_SUPPORT_RESTORING = "provider_support_restoring"


class _AutoDefaultSkipped(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def person_choice_skip_reason(app: "FastAPI") -> str:
    """Why the person's own choice (or a restore in flight) rules the default out, or ``""``.

    The person's choice: an agent already bound (only a session's model pick binds one
    when ``config.yaml`` names no provider), a model in the session defaults, or a model
    on the newest conversation. A provider support restore in flight makes every
    readiness answer transient, so no default is chosen from it.
    """
    if getattr(app.state, "agent", None) is not None:
        return AUTO_DEFAULT_SKIP_AGENT_BOUND
    defaults_store = getattr(app.state, "session_defaults", None)
    if defaults_store is not None:
        try:
            defaults = defaults_store.get()
        except Exception as exc:  # noqa: BLE001 - an unreadable store is not a choice
            logger.warning(
                "auto_default_lm_session_defaults_unreadable reason=session_defaults_unreadable"
                " error=%r",
                exc,
            )
        else:
            if defaults.provider_id and defaults.model_id:
                return AUTO_DEFAULT_SKIP_SESSION_DEFAULTS
    sessions = getattr(app.state, "sessions", None)
    most_recent = getattr(sessions, "most_recent", None)
    if callable(most_recent):
        session = most_recent()
        model = getattr(session, "model", None) or {}
        if model.get("provider_id") and model.get("model_id"):
            return AUTO_DEFAULT_SKIP_SESSION_MODEL
    from clio_agent.providers.support_restore import RESTORER  # noqa: PLC0415

    if any(job.state == "restoring" for job in RESTORER.jobs()):
        return AUTO_DEFAULT_SKIP_SUPPORT_RESTORING
    return ""


def _apply_auto_default_sync(
    app: "FastAPI", arc: "ARCMemory | None", provider_id: str, model: str
) -> None:
    from clio_agent.gact.server_boot import ensure_agent_sdk_preloaded  # noqa: PLC0415

    ensure_agent_sdk_preloaded()
    from clio_agent.agent import ClioAgent  # noqa: PLC0415
    from clio_agent.config import (  # noqa: PLC0415
        LMProviderConfig,
        create_chat_adapter,
        create_lm,
    )
    from clio_agent.gact.agent_initialization import mark_agent_ready  # noqa: PLC0415
    from clio_agent.gact.events import Event  # noqa: PLC0415
    from clio_agent.gact.providers.profile_store import ProviderProfileStore  # noqa: PLC0415
    from clio_agent.gact.providers.selection_store import persist_lm_selection  # noqa: PLC0415
    from clio_agent.gact.runtime.ambient_lm import install_process_default_lm  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _set_app_arc  # noqa: PLC0415
    from clio_agent.gact.tool_observer import _install_tool_runtime_hooks  # noqa: PLC0415
    from clio_agent.providers.lm_spec import spec_from_config  # noqa: PLC0415

    cfg = LMProviderConfig(
        provider=cast("ProviderKind", provider_id), provider_id=provider_id, model=model
    )
    if getattr(app.state, "agent", None) is not None:
        # An agent was bound for the person's own pick while this default was being
        # prepared: theirs stands.
        raise _AutoDefaultSkipped(AUTO_DEFAULT_SKIP_AGENT_BOUND)
    from clio_agent.gact import tool_host  # noqa: PLC0415

    new_lm = create_lm(cfg)
    new_adapter = create_chat_adapter(cfg)
    agent = tool_host.take(app)
    if agent is None:
        agent = ClioAgent(verbose=False, arc=arc, provider_config=cfg)
    agent.rebind_lms(cfg)
    install_process_default_lm(new_lm, new_adapter)

    default_spec = spec_from_config(cfg)
    store = getattr(app.state, "provider_profiles", None)
    app.state.provider_profiles = (
        store.with_default(default_spec)
        if isinstance(store, ProviderProfileStore)
        else ProviderProfileStore.seed(default_spec)
    )
    mark_agent_ready(app, agent)
    _set_app_arc(app, agent.arc)
    _install_tool_runtime_hooks(app)
    transport = {"codex": cfg.codex_transport, "claude_code": cfg.claude_code_transport}.get(
        provider_id
    )
    app.state.lm_config = {
        "provider_id": provider_id,
        "provider": provider_id,
        "api_base": cfg.api_base or "",
        "model": model,
        "thinking_level": cfg.thinking_level,
        "transport": transport,
        "provider_options": {},
    }
    app.state.want_agent = True
    app.state.lm_selection_persistence = persist_lm_selection(cfg, requested_api_base="")
    app.state.provider_catalog = None
    bus = getattr(app.state, "bus", None)
    if bus is not None:
        bus.publish(
            Event(
                type="lm.provider.changed",
                session_id="",
                payload={
                    "provider_id": provider_id,
                    "provider": provider_id,
                    "model": model,
                    "api_base": cfg.api_base or "",
                    "transport": transport,
                },
            )
        )


async def select_first_ready_provider_if_unconfigured(app: "FastAPI") -> tuple[str, str] | None:
    """Default an unconfigured fresh home to the first Ready provider's recommended model."""
    from clio_agent.gact.providers.boot_selection import explicit_lm_provider  # noqa: PLC0415
    from clio_agent.gact.server_boot import process_arc_off_loop  # noqa: PLC0415

    if explicit_lm_provider() or getattr(app.state, "lm_config", None):
        return None
    if getattr(app.state, "no_agent", False):
        return None
    skip = person_choice_skip_reason(app)
    if skip:
        logger.info("auto_default_lm_skipped reason=%s", skip)
        return None
    for provider_id in _AUTO_DEFAULT_ORDER:
        if provider_refusal(provider_id) is not None:
            logger.info(
                "auto_default_lm_skipped provider=%s reason=%s", provider_id, PROVIDER_NOT_ALLOWED
            )
            continue
        model = _ready_model_for(app, provider_id)
        if not model:
            continue
        try:
            from clio_agent.gact.session_host_agent import _lock  # noqa: PLC0415

            arc = await process_arc_off_loop(app)
            async with _lock(app):
                await asyncio.to_thread(_apply_auto_default_sync, app, arc, provider_id, model)
        except _AutoDefaultSkipped as skipped:
            logger.info("auto_default_lm_skipped reason=%s", skipped.reason)
            return None
        except Exception as exc:  # noqa: BLE001 - logged with typed reason; user can still pick
            logger.warning(
                "auto_default_lm_failed provider=%s model=%s reason=auto_default_bind_failed error=%r",
                provider_id,
                model,
                exc,
            )
            continue
        logger.info(
            "auto_default_lm_selected provider=%s model=%s reason=first_ready_provider_default",
            provider_id,
            model,
        )
        return provider_id, model
    return None


__all__ = ["select_first_ready_provider_if_unconfigured"]
