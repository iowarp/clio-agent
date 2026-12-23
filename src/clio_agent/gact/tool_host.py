"""The tool fleet for plugin pages and MCP App views before any model is chosen.

Adding a computer on the Compute page, or using any other plugin page, calls the
plugin's own MCP server; no model takes part. The runtime host (``ClioAgent``)
owns that fleet, but the server builds the host only for a chosen model
(:mod:`.session_host_agent`), so on a fresh install every page reported
"unavailable" until a model was picked.

:func:`ensure_tool_host` builds the same host without binding a model and keeps
it at ``app.state.tool_host``, apart from ``app.state.agent``: a turn still needs
a chosen model and is refused with ``agent_not_available`` ("Choose a model")
without one. When a model is chosen later, the builder binds it onto this host
(:func:`take`), so the servers a page already started keep running, and
:func:`retire` closes a host no published agent took over. There is never a
second fleet.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

__all__ = ["ensure_tool_host", "fleet_host", "retire", "take"]


def fleet_host(app: Any) -> Any:
    """The object that owns the tool fleets: the agent, else the model-less host."""

    state = getattr(app, "state", None)
    return getattr(state, "agent", None) or getattr(state, "tool_host", None)


def take(app: Any) -> Any:
    """The model-less host for a builder about to bind a model onto it, or ``None``."""

    return getattr(app.state, "tool_host", None)


def retire(app: Any, agent: Any) -> None:
    """Drop the model-less host once ``agent`` is published, closing it unless shared.

    A builder that bound its model onto the host (the same object, or a copy over the
    same executor) keeps its servers; any other host is closed off the loop.
    """

    host = getattr(app.state, "tool_host", None)
    app.state.tool_host = None
    if host is None or host is agent:
        return
    if getattr(host, "tool_executor", None) is getattr(agent, "tool_executor", None):
        return
    logger.info("tool host retired reason=agent_published_with_own_fleet")
    threading.Thread(target=host.shutdown, name="tool-host-retire", daemon=True).start()


async def ensure_tool_host(app: "FastAPI") -> None:
    """Build the model-less host when no host of any kind exists.

    Waits for a boot build in flight first (that build is the host). A failure
    propagates to the caller, which reports it on the page that asked.
    """

    from clio_agent.gact.session_host_agent import _lock  # noqa: PLC0415

    if fleet_host(app) is not None or getattr(app.state, "sessions", None) is None:
        return
    async with _lock(app):
        boot = getattr(app.state, "agent_construction_task", None)
        if boot is not None and not boot.done():
            await asyncio.shield(boot)
        if fleet_host(app) is not None:
            return
        from clio_agent.gact.server_boot import (  # noqa: PLC0415
            ensure_mcp_sdk_preloaded,
            process_arc_off_loop,
        )
        from clio_agent.gact.session_warmup import start_deferred_warmups  # noqa: PLC0415
        from clio_agent.gact.tool_observer import _install_tool_runtime_hooks  # noqa: PLC0415

        arc, _ = await asyncio.gather(
            process_arc_off_loop(app),
            asyncio.to_thread(ensure_mcp_sdk_preloaded),
        )
        from clio_agent.agent import ClioAgent  # noqa: PLC0415

        host = await asyncio.to_thread(ClioAgent, verbose=False, arc=arc, bind_lm=False)
        app.state.tool_host = host
        _install_tool_runtime_hooks(app)
        start_deferred_warmups(app)
        logger.info("tool host built reason=page_call_without_model")
