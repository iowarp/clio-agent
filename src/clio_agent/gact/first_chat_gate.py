"""Priority gate keeping optional background installs behind the first chat.

CLIO starts several heavy optional jobs at boot: marketplace sync, Playwright
Chromium install, managed Office/document packages, non-Copilot bundled
archives, plugin MCP ``uv sync`` prebuilds (``relay``), launch warmups, and the
cold doctor pass. Running them eagerly at launch starves the first conversation
for CPU, disk, and network.

This gate gives the first chat uncontested priority on real servers
(``app.state.server_boot``): optional background jobs wait until either
1. the first assistant reply starts streaming (or the first turn settles),
2. the server stays idle with no active user turn for ``idle_delay_s``, or
3. the first message needs a marketplace sync that is itself waiting on this gate.

In-process test apps (``server_boot`` unset) pass through immediately.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI

DEFAULT_IDLE_DELAY_S = 12.0
DEFAULT_MAX_WAIT_S = 90.0


def _ensure_event(app: Any) -> asyncio.Event:
    event = getattr(app.state, "first_chat_gate_event", None)
    if isinstance(event, asyncio.Event):
        return event
    event = asyncio.Event()
    app.state.first_chat_gate_event = event
    return event


def _release(app: Any, reason: str) -> None:
    event = getattr(app.state, "first_chat_gate_event", None)
    already_set = isinstance(event, asyncio.Event) and event.is_set()
    if already_set:
        return
    if not isinstance(event, asyncio.Event):
        # Event may not have been created on a loop yet; record flag so the
        # first waiter observes it immediately without touching a foreign loop.
        app.state.first_chat_gate_released = reason
        return
    loop = getattr(app.state, "mcp_app_loop", None)
    if loop is not None and loop.is_running():
        loop.call_soon_threadsafe(event.set)
    else:
        event.set()
    app.state.first_chat_gate_released = reason
    from clio_agent.gact import boot_timing  # noqa: PLC0415

    boot_timing.mark(app, f"background_slot_open({reason})")


def note_message_submitted(app: Any) -> None:
    """Record that a user message arrived at POST /messages before turn setup finishes."""
    if app is None or not getattr(app.state, "server_boot", False):
        return
    app.state.first_chat_message_submitted = True


def note_first_chat_needs_toolset(app: Any) -> None:
    """Wake recovery and, only if deferred, marketplace sync for the first message.

    Local sync already runs independently. Recovery still needs to finish before
    post-boot task results can wake a conversation, even before its first reply.
    """
    if app is None or not getattr(app.state, "server_boot", False):
        return
    if getattr(app.state, "plugin_sync_local_prebuilt", False):
        obligations = getattr(app.state, "obligations", None)
        if obligations is not None:
            obligations.wake_for_first_chat()
        return
    _release(app, "first_chat_needs_toolset")


def note_turn_started(app: Any) -> None:
    """Record that a user turn is in flight so the idle timer waits for it."""
    if app is None or not getattr(app.state, "server_boot", False):
        return
    active = int(getattr(app.state, "first_chat_active_turns", 0) or 0)
    app.state.first_chat_active_turns = active + 1


def note_first_reply_underway(app: Any) -> None:
    """Release deferred background installs once the first reply is streaming."""
    if app is None or not getattr(app.state, "server_boot", False):
        return
    _release(app, "first_reply_underway")


def note_page_open_started(app: Any) -> None:
    """Record that a plugin page open is in flight so idle background installs wait."""
    if app is None or not getattr(app.state, "server_boot", False):
        return
    active = int(getattr(app.state, "first_chat_active_page_opens", 0) or 0)
    app.state.first_chat_active_page_opens = active + 1


def note_page_open_finished(app: Any) -> None:
    """Decrement active page opens and release background installs once interactive work settles."""
    if app is None or not getattr(app.state, "server_boot", False):
        return
    active = int(getattr(app.state, "first_chat_active_page_opens", 0) or 0)
    remaining = max(0, active - 1)
    app.state.first_chat_active_page_opens = remaining
    if remaining == 0 and int(getattr(app.state, "first_chat_active_turns", 0) or 0) == 0:
        _release(app, "first_page_ready")


def note_turn_finished(app: Any) -> None:
    """Decrement active turns and release deferred background installs."""
    if app is None or not getattr(app.state, "server_boot", False):
        return
    active = int(getattr(app.state, "first_chat_active_turns", 0) or 0)
    app.state.first_chat_active_turns = max(0, active - 1)
    _release(app, "first_turn_settled")


async def wait_for_background_slot(
    app: "FastAPI",
    *,
    idle_delay_s: float = DEFAULT_IDLE_DELAY_S,
    max_wait_s: float = DEFAULT_MAX_WAIT_S,
) -> str:
    """Wait until the first chat reply is underway or the server goes idle."""
    if not getattr(app.state, "server_boot", False):
        return "test_app"
    released = getattr(app.state, "first_chat_gate_released", None)
    if isinstance(released, str):
        return released
    event = _ensure_event(app)
    if event.is_set():
        return str(getattr(app.state, "first_chat_gate_released", "released"))

    # Wait for task_runtime readiness and startup provider discovery first so the
    # idle clock starts only once the user can actually send a message, and heavy
    # background installs never starve cold Copilot discovery on a clean home.
    for attr in ("task_runtime_readiness", "provider_catalog_startup_task"):
        dep = getattr(app.state, attr, None)
        if dep is not None and not dep.done():
            try:
                await asyncio.shield(dep)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                pass

    if event.is_set():
        return str(getattr(app.state, "first_chat_gate_released", "released"))

    deadline = time.monotonic() + max(idle_delay_s, max_wait_s)
    try:
        await asyncio.wait_for(event.wait(), timeout=idle_delay_s)
        return str(getattr(app.state, "first_chat_gate_released", "first_reply_underway"))
    except asyncio.TimeoutError:
        pass

    # If no user message, turn, or plugin page open is in flight after idle_delay_s,
    # the machine is idle.
    has_active = (
        int(getattr(app.state, "first_chat_active_turns", 0) or 0) > 0
        or int(getattr(app.state, "first_chat_active_page_opens", 0) or 0) > 0
        or bool(getattr(app.state, "first_chat_message_submitted", False))
    )
    if not has_active:
        _release(app, "idle")
        return "idle"

    # A user turn IS active; wait until its first reply arrives (bounded by max_wait_s).
    remaining = max(0.0, deadline - time.monotonic())
    if remaining > 0.0:
        try:
            await asyncio.wait_for(event.wait(), timeout=remaining)
            return str(getattr(app.state, "first_chat_gate_released", "first_reply_underway"))
        except asyncio.TimeoutError:
            pass
    _release(app, "max_wait")
    return "max_wait"
