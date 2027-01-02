"""Prepare what an agent's plugins need as soon as the agent is loaded.

One rule for every server, whoever started it: the plugins of a loaded agent decide what is
prepared, by the ``runtimes``, ``requirements`` and ``npm_requirements`` each of them states. The preparation runs
in the background, so an agent that uses such a tool later finds it ready, and one that uses
it at once waits for it. An agent without those plugins starts nothing.

An agent is loaded:

* when the server starts, for the agent new conversations get by default
  (:func:`load_default_agent`). A script's server has none: a script names its agent with
  each conversation;
* when a conversation is created or opened, or its agent or plugins change
  (:func:`load_session_agent`, from the session warm-up);
* when a turn begins (:func:`load`), which covers a subagent's conversation and a turn
  given to another agent.

Each runtime is prepared at most once per server from here; one that failed is prepared
again by the next tool that needs it. Its outcome is a step of ``GET /v1/health``'s ``boot``
block. ``browser.prepare_at_start`` and ``CLIO_SKIP_BACKGROUND_PACKAGE_PREP`` turn this
early start off, and leave the preparation to the first use.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from clio_agent.runtime import managed_runtimes, trace

__all__ = ["load", "load_default_agent", "load_session_agent"]

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()


def _state(app: Any) -> tuple[set[str], set[tuple[str, str]]]:
    """The runtimes looked after in this server, and the ``(session, digest)`` looked at."""

    found = getattr(app.state, "agent_runtimes", None)
    if found is None:
        found = app.state.agent_runtimes = (set(), set())
    return found


def load(app: Any, runtimes: Iterable[str], *, why: str) -> None:
    """Start preparing what the plugins of a loaded agent need (its resolution's
    ``runtimes``); returns at once.

    Only a served CLIO does (``app.state.server_boot``), never an in-process test app.
    """

    if not getattr(app.state, "server_boot", False):
        return
    for runtime in managed_runtimes.named(runtimes):
        with _LOCK:
            started, _ = _state(app)
            if runtime.id in started:
                continue
            started.add(runtime.id)
        trace.event("BOOT", "%s needed by a loaded agent why=%s", runtime.id, why)
        threading.Thread(
            target=_run, args=(app, runtime), name=f"clio-prepare-{runtime.id}", daemon=True
        ).start()


def _run(app: Any, runtime: managed_runtimes.ManagedRuntime) -> None:
    from clio_agent.gact import boot_timing  # noqa: PLC0415

    def work() -> dict[str, Any]:
        off = runtime.off()
        return {"status": "skipped", "reason": off} if off else runtime.prepare().result()

    boot_timing.timeline(app).run(
        runtime.id,
        work,
        lambda outcome: "ok" if outcome["status"] == "ready" else str(outcome["reason"]),
    )


def load_packages(app: Any, plugins: Iterable[Mapping[str, Any]]) -> None:
    """Start fetching the Python and npm packages of the plugins of a loaded agent (a resolution's
    rows); returns at once. What is there already is left as it is, and what is wrong is told by the
    tool, page or program that needs them."""

    if not getattr(app.state, "server_boot", False) or managed_runtimes.packages_off():
        return
    wanted = [row for row in plugins if row.get("requirements") or row.get("npm_requirements")]
    if wanted:
        threading.Thread(
            target=_packages, args=(app, wanted), name="clio-prepare-packages", daemon=True
        ).start()


def _packages(app: Any, rows: Iterable[Mapping[str, Any]]) -> None:
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.plugins.environment_errors import PluginPackagesError  # noqa: PLC0415
    from clio_agent.plugins.npm_locks import start_npm  # noqa: PLC0415 - heavy
    from clio_agent.plugins.worker_environment import start_environment  # noqa: PLC0415

    store = plugin_service(app).store
    kinds = (("npm_requirements", start_npm), ("requirements", start_environment))
    for row in rows:
        whose = (str(row["marketplace"]), str(row["id"]), Path(row["root"]))
        for key, start in kinds:
            if not (needs := row.get(key)):
                continue
            try:
                start(store, *whose, needs)
            except (PluginPackagesError, OSError) as exc:
                logger.warning(
                    "plugin packages not started reason=start_failed plugin=%s kind=%s: %s",
                    *(whose[1], key, exc),
                )


def load_session_agent(app: Any, session_id: str, *, why: str) -> None:
    """:func:`load` the agent a conversation is pinned to, off the caller's thread."""

    from clio_agent.gact.agents.resolution import AGENT_RESOLUTION_KEY  # noqa: PLC0415

    if not getattr(app.state, "server_boot", False):
        return
    session = app.state.sessions.get(session_id)
    digest = str((getattr(session, "metadata", None) or {}).get(AGENT_RESOLUTION_KEY) or "")
    with _LOCK:
        _, seen = _state(app)
        if (session_id, digest) in seen:
            return
        seen.add((session_id, digest))

    def run() -> None:
        from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
            SessionAgentUnavailable,
            session_resolution,
        )

        try:
            resolution = session_resolution(app, session_id)
            load(app, resolution.runtimes, why=why)
            load_packages(app, resolution.plugins)
        except SessionAgentUnavailable as exc:  # the conversation says so; its turn retries
            trace.event("BOOT", "agent not loaded session=%s reason=%s", session_id, exc.reason)
        except Exception:  # noqa: BLE001 - never fails a session; its next turn loads it
            logger.exception("agent_runtimes_not_loaded session=%s", session_id)

    threading.Thread(target=run, name=f"clio-agent-runtimes-{session_id}", daemon=True).start()


def load_default_agent(app: Any) -> None:
    """:func:`load` the agent new conversations get by default (reads the plugin store:
    call off the loop, after the marketplace that ships it is installed)."""

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        default_agent_ref,
        default_conversation_mode,
        resolve_for_session,
    )

    ref = default_agent_ref(app)
    try:
        resolution = resolve_for_session(app, ref, mode=default_conversation_mode(app))
    except SessionAgentUnavailable as exc:  # its first conversation is refused with this
        logger.warning("default agent %s not loaded reason=%s", ref, exc.reason)
        return
    load(app, resolution.runtimes, why="server_start")
    load_packages(app, resolution.plugins)
