"""A session with an ACP program, the turn under way in it, and how that turn ended."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from clio_agent.gact.external_agents.tool_presentation import (
    TERMINAL_TOOL_STATUSES,
    present_external_tool_call,
)
from clio_agent.gact.external_agents.types import (
    EventCallback,
    ExternalAgentSettingsState,
    ExternalAgentTurnOutcome,
    ExternalAgentTurnStatus,
    PermissionCallback,
    SettingsCallback,
)

if TYPE_CHECKING:
    from clio_agent.gact.external_agents.acp_connection import AcpConnection


@dataclass
class ActiveTurn:
    turn_id: str
    on_event: EventCallback | None
    on_settings: SettingsCallback | None
    on_permission: PermissionCallback | None
    timeline: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    started: dict[str, float] = field(default_factory=dict)
    usage: dict[str, Any] | None = None
    cancelled: bool = False
    approvals_closed: threading.Event = field(default_factory=threading.Event)
    #: What ends the wait of each permission request under way.
    approvals: set[threading.Event] = field(default_factory=set)
    next_prompts: list[str] = field(default_factory=list)
    steer_result: Mapping[str, Any] | None = None

    def cancel(self) -> None:
        """Wake approval workers without cancelling the runner recording this outcome."""
        self.cancelled = True
        self.close_approvals()

    def close_approvals(self) -> None:
        """End every wait for a person's permission: nothing of this turn is asked any more."""
        self.approvals_closed.set()
        for stopped in list(self.approvals):
            stopped.set()

    def append_text(self, kind: str, text: str, message_id: str) -> None:
        """Keep token boundaries verbatim; separate distinct peer messages."""
        previous = self.timeline[-1] if self.timeline else {}
        new_part = previous.get("type") != kind or bool(
            message_id and previous.get("message_id") and previous["message_id"] != message_id
        )
        if new_part:
            self.timeline.append({"type": kind, "message_id": message_id, "chunks": []})
        elif message_id:
            previous["message_id"] = message_id
        self.timeline[-1]["chunks"].append(text)
        if self.on_event:
            self.on_event(
                {
                    "type": "text_delta" if kind == "text" else "thought_delta",
                    "turn_id": self.turn_id,
                    "new_part": new_part,
                    "text": text,
                }
            )

    def record_tool(self, call: dict[str, Any]) -> None:
        """Track elapsed time from the first observation to the first terminal update."""
        call_id = call["toolCallId"]
        terminal = call.get("status") in TERMINAL_TOOL_STATUSES
        if call_id not in self.tool_calls:
            self.timeline.append({"type": "tool", "tool_call_id": call_id})
            if not terminal:
                self.started[call_id] = time.monotonic()
                call["started_at"] = datetime.now(timezone.utc).isoformat()
        if terminal and "completed_at" not in call:
            call["completed_at"] = datetime.now(timezone.utc).isoformat()
            if call_id in self.started:
                call["duration_ms"] = (time.monotonic() - self.started.pop(call_id)) * 1000
        call["presentation"] = present_external_tool_call(call)
        self.tool_calls[call_id] = call
        if self.on_event:
            self.on_event(
                {
                    "type": "tool_call",
                    "turn_id": self.turn_id,
                    "tool_call": call,
                    "presentation": call["presentation"],
                }
            )


@dataclass
class AcpSession:
    session_id: str
    remote_session_id: str
    client: AcpConnection
    agent_cwd: str
    agent_capabilities: dict[str, Any]
    settings: ExternalAgentSettingsState
    cwd: str = ""
    instance_home: str = ""
    steering: bool = False
    direct_route: Mapping[str, Any] | None = None
    route: str = "local"
    launch_metadata: dict[str, Any] = field(default_factory=dict)
    on_settings: SettingsCallback | None = None
    active_turn: ActiveTurn | None = None
    turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    steer_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    settings_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: What ends the wait of each question under way, and of a link by its elicitation ID.
    questions: set[asyncio.Event] = field(default_factory=set)
    links: dict[str, asyncio.Event] = field(default_factory=dict)

    @property
    def distro(self) -> str:
        """The WSL distribution it runs in, if any."""
        meta = self.launch_metadata
        return str(meta.get("wsl_distro") or meta.get("distro") or "").strip()

    def retire_questions(self) -> None:
        for stopped in self.questions:
            stopped.set()


#: Why a program stopped short of the end of a turn, as ACP's stop reasons say it.
_STOPPED_SHORT = {
    "refusal": ("agent_refusal", "External agent refused the request"),
    "max_tokens": (
        "acp_max_tokens",
        "External agent stopped before completing the turn (max_tokens)",
    ),
    "max_turn_requests": (
        "acp_max_turn_requests",
        "External agent stopped before completing the turn (max_turn_requests)",
    ),
}


def answered(turn: ActiveTurn, result: Mapping[str, Any]) -> ExternalAgentTurnOutcome:
    """The outcome of a turn whose prompt the program answered."""
    stop_reason = str(result["stopReason"])
    error = None
    status: ExternalAgentTurnStatus = "completed"
    if turn.cancelled or stop_reason == "cancelled":
        status = stop_reason = "cancelled"
    elif stop_reason != "end_turn":
        code, message = _STOPPED_SHORT.get(
            stop_reason, (f"acp_{stop_reason}", f"External agent stopped with {stop_reason!r}")
        )
        status, error = "failed", {"error": code, "message": message, "recoverable": True}
    return outcome(turn, status=status, stop_reason=stop_reason, error=error, raw=dict(result))


def outcome(
    turn: ActiveTurn,
    *,
    status: ExternalAgentTurnStatus,
    stop_reason: str,
    error: dict[str, Any] | None = None,
    raw: dict[str, Any] | None = None,
) -> ExternalAgentTurnOutcome:
    """The outcome of a turn: what was said and done in it, in order."""
    parts: list[dict[str, Any]] = []
    for call in list(turn.tool_calls.values()):
        if call.get("status") not in TERMINAL_TOOL_STATUSES:
            turn.record_tool(
                {
                    **call,
                    "status": "cancelled" if status == "cancelled" else "interrupted",
                    "error": f"Agent stopped without a tool result ({stop_reason})",
                }
            )
    for item in turn.timeline:
        if item["type"] == "tool":
            call = turn.tool_calls[item["tool_call_id"]]
            parts.append(
                {
                    **item,
                    "tool_name": call.get("name")
                    or call.get("title")
                    or call.get("kind")
                    or "tool",
                    "status": call.get("status") or "pending",
                    "presentation": call["presentation"],
                    **{
                        k: call[k] for k in ("error", "declined_reason", "duration_ms") if k in call
                    },
                }
            )
        else:
            parts.append({"type": item["type"], "text": "".join(item["chunks"])})
    reply = "\n\n".join(part["text"] for part in parts if part["type"] == "text")
    return ExternalAgentTurnOutcome(
        status=status,
        stop_reason=stop_reason,
        reply_text=reply,
        parts=tuple(parts),
        tool_calls=tuple(turn.tool_calls.values()),
        error=error,
        usage=turn.usage,
        raw=raw,
    )
