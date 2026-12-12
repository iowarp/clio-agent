"""Bounded Copilot SDK lifecycle phases and teardown (:mod:`clio_agent.providers.copilot.sessions`).

Every control call on the Copilot SDK — runtime start, session open, toolset update,
turn send, pending-tool answer, session abort, session disconnect/delete, and client
shutdown — goes through :mod:`clio_agent.providers.phase_bounds` so a silent or wedged
runtime can never hold a GACT turn or pool teardown open forever.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from clio_agent.providers.copilot.native_tools import (
    NativeTools,
    answer_pending,
    replace_tools,
)
from clio_agent.providers.phase_bounds import (
    await_bounded_teardown,
    await_provider_phase,
    kill_owned_client_process_tree,
)

__all__ = [
    "abort_copilot_session",
    "drop_copilot_session",
    "log_copilot_turn_done",
    "open_copilot_session",
    "relay_copilot_send",
    "replace_copilot_tools_bounded",
    "start_copilot_client",
    "stop_copilot_client",
]

logger = logging.getLogger(__name__)


def log_copilot_turn_done(
    gact_session_id: str, started_at: float, first_output_at: float | None
) -> None:
    """Log per-turn Copilot model latency (first output and total to idle)."""
    now = time.monotonic()
    ttft = (
        f"{(first_output_at - started_at) * 1000.0:.0f}" if first_output_at is not None else "none"
    )
    logger.info(
        "copilot_turn_done session=%s first_output_ms=%s model_total_ms=%.0f",
        gact_session_id,
        ttft,
        (now - started_at) * 1000.0,
    )


def _ping_callback(client: Any) -> Callable[[], Any] | None:
    if client is not None and callable(getattr(client, "ping", None)):
        return lambda: client.ping("clio-phase-stall")
    return None


async def start_copilot_client(
    client: Any,
    *,
    gact_session_id: str = "",
    stall_wait_s: float | None = None,
    silence_limit_s: float | None = None,
    abandon: threading.Event | None = None,
    on_stall: Callable[[Any], None] | None = None,
) -> None:
    """Start ``client`` under the phase stall ladder; kill any stray child on failure."""
    t0 = time.monotonic()
    try:
        await await_provider_phase(
            client.start(),
            provider_id="copilot",
            phase="connect",
            session_id=gact_session_id,
            first_wait_s=stall_wait_s,
            limit_s=silence_limit_s,
            abandon=abandon,
            on_stall=on_stall,
        )
    except BaseException:
        if hasattr(client, "force_stop"):
            await await_bounded_teardown(
                client.force_stop(),
                provider_id="copilot",
                phase="force_shutdown",
                session_id=gact_session_id,
            )
        kill_owned_client_process_tree(client, provider_id="copilot", session_id=gact_session_id)
        raise
    logger.info(
        "copilot_client_started session=%s connect_ms=%.0f",
        gact_session_id,
        (time.monotonic() - t0) * 1000.0,
    )


async def open_copilot_session(
    client: Any,
    *,
    handle: str,
    create_kwargs: dict[str, Any],
    gact_session_id: str = "",
    stall_wait_s: float | None = None,
    silence_limit_s: float | None = None,
    abandon: threading.Event | None = None,
    on_stall: Callable[[Any], None] | None = None,
) -> Any:
    """Create a Copilot SDK session within the configured silence bound."""
    t0 = time.monotonic()
    session = await await_provider_phase(
        client.create_session(session_id=handle, **create_kwargs),
        provider_id="copilot",
        phase="open_session",
        session_id=gact_session_id,
        first_wait_s=stall_wait_s,
        limit_s=silence_limit_s,
        abandon=abandon,
        ping=_ping_callback(client),
        on_stall=on_stall,
    )
    logger.info(
        "copilot_session_opened session=%s model=%s open_ms=%.0f",
        gact_session_id,
        create_kwargs.get("model", ""),
        (time.monotonic() - t0) * 1000.0,
    )
    return session


async def replace_copilot_tools_bounded(
    client: Any,
    session: Any,
    tools: NativeTools,
    *,
    gact_session_id: str = "",
    stall_wait_s: float | None = None,
    silence_limit_s: float | None = None,
    abandon: threading.Event | None = None,
    on_stall: Callable[[Any], None] | None = None,
) -> None:
    """Update a live Copilot session's registered tools within the silence bound."""
    await await_provider_phase(
        replace_tools(session, tools),
        provider_id="copilot",
        phase="configure_tools",
        session_id=gact_session_id,
        first_wait_s=stall_wait_s,
        limit_s=silence_limit_s,
        abandon=abandon,
        ping=_ping_callback(client),
        on_stall=on_stall,
    )


async def relay_copilot_send(
    client: Any,
    session: Any,
    *,
    payload: str,
    attachments: list[dict[str, Any]],
    answers: tuple[tuple[str, Any], ...] | None,
    gact_session_id: str = "",
    stall_wait_s: float | None = None,
    silence_limit_s: float | None = None,
    abandon: threading.Event | None = None,
    on_stall: Callable[[Any], None] | None = None,
) -> None:
    """Dispatch ``session.send`` and any pending tool answers under the stall ladder."""
    t0 = time.monotonic()
    ping_cb = _ping_callback(client)
    if answers is None:
        await await_provider_phase(
            session.send(payload, attachments=attachments or None),
            provider_id="copilot",
            phase="send",
            session_id=gact_session_id,
            first_wait_s=stall_wait_s,
            limit_s=silence_limit_s,
            abandon=abandon,
            ping=ping_cb,
            on_stall=on_stall,
        )
        logger.info(
            "copilot_send_ack session=%s send_ack_ms=%.0f",
            gact_session_id,
            (time.monotonic() - t0) * 1000.0,
        )
        return
    if payload:
        await await_provider_phase(
            session.send(payload, attachments=attachments or None, mode="immediate"),
            provider_id="copilot",
            phase="send",
            session_id=gact_session_id,
            first_wait_s=stall_wait_s,
            limit_s=silence_limit_s,
            abandon=abandon,
            ping=ping_cb,
            on_stall=on_stall,
        )
    await await_provider_phase(
        answer_pending(session, answers),
        provider_id="copilot",
        phase="answer_tools",
        session_id=gact_session_id,
        first_wait_s=stall_wait_s,
        limit_s=silence_limit_s,
        abandon=abandon,
        ping=ping_cb,
        on_stall=on_stall,
    )


async def drop_copilot_session(client: Any, session: Any, session_id: str | None) -> None:
    """Disconnect and delete a Copilot session within bounded teardown windows."""
    if session is None:
        return
    sid = session_id or ""
    ok, _ = await await_bounded_teardown(
        session.disconnect(),
        provider_id="copilot",
        phase="disconnect_session",
        session_id=sid,
    )
    if ok and client is not None and session_id:
        await await_bounded_teardown(
            client.delete_session(session_id),
            provider_id="copilot",
            phase="delete_session",
            session_id=sid,
        )


async def stop_copilot_client(client: Any, *, wedged: bool = False) -> None:
    """Stop ``client`` boundedly, escalating to ``force_stop`` + process-tree kill."""
    if client is None:
        return
    ok = False
    if not wedged:
        ok, _ = await await_bounded_teardown(client.stop(), provider_id="copilot", phase="shutdown")
    if not ok:
        logger.warning("copilot client stop failed or timed out; forcing reason=copilot_force_stop")
        if hasattr(client, "force_stop"):
            await await_bounded_teardown(
                client.force_stop(), provider_id="copilot", phase="force_shutdown"
            )
        kill_owned_client_process_tree(client, provider_id="copilot")


async def abort_copilot_session(session: Any, session_id: str | None) -> None:
    """Send ``session.abort()`` within a bounded teardown window."""
    if session is None:
        return
    await await_bounded_teardown(
        session.abort(),
        provider_id="copilot",
        phase="abort",
        session_id=session_id or "",
    )
