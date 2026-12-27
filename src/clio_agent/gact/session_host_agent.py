"""Build the runtime host from a session's own model selection, on its first message.

The server builds its host agent (``ClioAgent``: tool fleet, ARC keystone,
registry) at boot only for a provider the user explicitly selected. On a fresh
install there is none (the committed ``lm_studio`` default is not a selection),
so the process runs agent-less. Picking a model in the composer is nevertheless
a complete choice: the message carries it as its model reference (or the session
carries it as its default), and every turn already runs on that reference
(``turn_forward._apply_turn_model_selection``). What was missing was the host
itself, so the first turn of such a session was refused with
``agent_not_available`` and the client papered over it by demanding a global
"apply in Settings" step first.

:func:`ensure_host_agent` closes that: when no host exists and the message (or
its session) names a model, it builds the host for exactly that provider/model
-- once, under a lock, reusing an in-flight boot construction -- and publishes it
the way a provider bind does. It does NOT record a global provider selection:
the health row keeps reporting ``lm_provider_unconfigured`` and nothing is
written to the config file. A build failure is recorded as the typed
``agent_init_error`` the message route already reports.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from clio_agent.gact import agent_initialization
from clio_agent.gact.server_boot import process_arc_off_loop
from clio_agent.policy.model_providers import provider_refusal

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.config import LMProviderConfig
    from clio_agent.gact.message_contract import PostMessageRequest
    from clio_agent.gact.types import ModelRef

logger = logging.getLogger(__name__)

__all__ = ["ensure_host_agent", "ensure_session_host"]


def selected_ref(app: "FastAPI", sid: str, req: "PostMessageRequest") -> "ModelRef | None":
    """The message's model reference, else its session's; ``None`` when neither names one."""

    from clio_agent.gact.providers.config import _model_ref_dict  # noqa: PLC0415
    from clio_agent.gact.types import ModelRef  # noqa: PLC0415

    session = app.state.sessions.get(sid)
    for candidate in (req.model, getattr(session, "model", None)):
        if candidate is None:
            continue
        ref = ModelRef(**_model_ref_dict(candidate))
        if ref.provider_id.strip() and ref.model_id.strip():
            return ref
    return None


def _host_config(ref: "ModelRef") -> "LMProviderConfig":
    """The provider config the host is built with: exactly the selected reference.

    Raises:
        ValueError: the reference names a removed transport (plain-language message).
    """

    from clio_agent.config import LMProviderConfig  # noqa: PLC0415
    from clio_agent.gact.providers.config import removed_transport_message  # noqa: PLC0415

    if refusal := removed_transport_message(ref):
        raise ValueError(refusal)
    return LMProviderConfig(provider_id=ref.provider_id, model=ref.model_id)


def _lock(app: "FastAPI") -> asyncio.Lock:
    lock = getattr(app.state, "session_host_agent_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        app.state.session_host_agent_lock = lock
    return lock


def _publish(app: "FastAPI", agent: Any) -> None:
    """Publish a freshly built host exactly as a provider bind publishes one."""

    from clio_agent.gact.runtime.ambient_lm import install_process_default_lm  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _set_app_arc  # noqa: PLC0415
    from clio_agent.gact.tool_observer import _install_tool_runtime_hooks  # noqa: PLC0415

    agent_initialization.update_provider_profile(app, agent)
    install_process_default_lm(
        getattr(agent, "_main_lm", None), getattr(agent, "_dspy_adapter", None)
    )
    if getattr(agent, "arc", None) is not None:
        _set_app_arc(app, agent.arc)
    app.state.agent_init_error = ""
    agent_initialization.mark_agent_ready(app, agent)
    _install_tool_runtime_hooks(app)


async def ensure_host_agent(app: "FastAPI", sid: str, req: "PostMessageRequest") -> None:
    """Build the host for this message's selected model when the server has none.

    A no-op when a host exists or nothing names a model (the route then reports
    ``agent_not_available`` as before). Never raises: a failed build is recorded
    through :func:`agent_initialization.record_init_failure`, which the route turns
    into a typed 503 carrying ``agent_init_error``.

    Args:
        app: The serving GACT application.
        sid: The session the message is for.
        req: The incoming message request.
    """

    if app.state.agent is not None:
        return
    # On a clean home, startup provider discovery (including early copilot-runtime
    # extraction/staging and auto-default LM binding) runs concurrently with boot.
    # Wait briefly for it before rejecting a first message as agent_not_available.
    startup_catalog = getattr(app.state, "provider_catalog_startup_task", None)
    if startup_catalog is not None and not startup_catalog.done():
        try:
            await asyncio.wait_for(asyncio.shield(startup_catalog), timeout=30.0)
        except Exception:  # noqa: BLE001 - fall through to normal host selection / 503
            pass
    if app.state.agent is not None:
        return
    ref = selected_ref(app, sid, req)
    if ref is None or provider_refusal(ref.provider_id) is not None:
        return  # a provider the policy refuses builds no host; acceptance says why
    async with _lock(app):
        boot = getattr(app.state, "agent_construction_task", None)
        if boot is not None and not boot.done():
            await asyncio.shield(boot)  # a boot build in flight is the host; share it
        if app.state.agent is not None:
            return
        try:
            cfg = _host_config(ref)
            from clio_agent.gact import server_boot, tool_host  # noqa: PLC0415

            await asyncio.to_thread(server_boot.ensure_agent_sdk_preloaded)
            from clio_agent.agent import ClioAgent  # noqa: PLC0415

            agent = tool_host.take(app)  # a page's model-less host: bind the model onto it
            if agent is not None:
                await asyncio.to_thread(agent.rebind_lms, cfg)
            else:
                arc = await process_arc_off_loop(app)
                agent = await asyncio.to_thread(
                    ClioAgent, verbose=False, arc=arc, provider_config=cfg
                )
        except Exception as exc:  # noqa: BLE001 - surfaced as the typed agent_init_error
            logger.warning(
                "session host agent build failed reason=session_host_agent_failed "
                "session=%s provider=%s model=%s error=%r",
                sid,
                ref.provider_id,
                ref.model_id,
                exc,
            )
            agent_initialization.record_init_failure(app, exc, stage="session_host")
            return
        _publish(app, agent)
        logger.info(
            "session host agent built reason=session_model_selection session=%s "
            "provider=%s model=%s",
            sid,
            ref.provider_id,
            ref.model_id,
        )


async def ensure_session_host(app: "FastAPI", sid: str) -> None:
    """Build the host a call made outside any turn runs on.

    After a restart only a posted message built the host, so a plugin tab or an
    MCP App used before the session's first turn found no agent at all. The
    session's model is the same complete choice here. With none, the page still
    needs its servers, not a model: the model-less host is built instead
    (:mod:`.tool_host`), and turns keep asking for a model.
    """

    state = getattr(app, "state", None)
    if getattr(state, "sessions", None) is None:
        return
    from clio_agent.gact import plugin_pages, tool_host  # noqa: PLC0415

    if tool_host.fleet_host(app) is not None:
        return
    # Plugin pages never call an LM; build the model-less tool host immediately
    # instead of waiting up to 30 s on startup provider catalog discovery.
    if plugin_pages.page_context(app, sid) is not None:
        await tool_host.ensure_tool_host(app)
        return
    from clio_agent.gact.types import PostMessageRequest  # noqa: PLC0415

    await ensure_host_agent(app, sid, PostMessageRequest(text=""))
    await tool_host.ensure_tool_host(app)
