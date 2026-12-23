"""GACT 0.3 message submission and acceptance models."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# The desktop's Deep Research execution mode is a product-level overlay.  Keep
# the marketplace artifact id at the message-contract boundary so every client
# (desktop, REST, queued promotion) selects the same real coordinator rather
# than merely changing routing flags on whichever base agent happens to be open.
DEEP_RESEARCH_AGENT = "clio/deep-researcher"

from clio_agent.gact.types import ModelRef, Part
from clio_agent.traceparent import parse_traceparent


class MessageBehavior(BaseModel):
    """User-selected behavior captured with a message or queued item."""

    #: The message's own thinking level, applied to this turn only
    #: (``gact.turn_reasoning``). ``None`` means "use the configured level" -- a
    #: fabricated default here would silently override the user's setting.
    reasoning_effort: Optional[
        Literal["off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"]
    ] = None
    #: The level for this turn when the session is in plan mode, in place of
    #: ``reasoning_effort`` (``gact.plan_reasoning``). ``None`` uses the configured
    #: ``lm.plan_thinking_level``, else the model's highest level.
    plan_reasoning_effort: Optional[
        Literal["off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"]
    ] = None
    execution_mode: Literal["execute", "plan", "deep_research"] = Field(
        default="execute",
        description="deep_research runs this turn as the deep-research agent. plan labels the "
        "message in the transcript and changes nothing about the turn: the session's mode "
        "decides whether it plans.",
    )
    confirmation_policy: Literal["ask", "auto-edits", "bypass", "ai-review", "spotter-ai"] = Field(
        default="ask",
        description="What the sender's composer showed, kept with the message. It decides "
        "nothing: the session's approval_mode does.",
    )


def continued_behavior(messages: Any) -> dict[str, Any]:
    """The behavior a continuation turn carries: that of the person's latest message.

    A continuation (a restart's recovery, a task result, an approval) continues the
    request the person last sent, so it runs with the behavior they chose for it. A
    Deep research request keeps its deep-researcher agent after a restart instead of
    resuming as the conversation's default agent. ``{}`` when no message chose one.
    """

    for message in reversed(list(messages or ())):
        if getattr(message, "role", "") != "user":
            continue
        metadata = getattr(message, "metadata", None)
        behavior = metadata.get("behavior") if isinstance(metadata, dict) else None
        return dict(behavior) if isinstance(behavior, dict) else {}
    return {}


class OutputRequest(BaseModel):
    """The typed result a message asks for (:mod:`clio_agent.gact.agents.typed_output`)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    #: The JSON Schema (Draft 2020-12) the agent's output must match; ``schema`` on the wire.
    json_schema: dict[str, Any] = Field(alias="schema")
    #: How many times the agent may correct an output that does not match.
    retries: int = Field(default=3, ge=0)


class PostMessageRequest(BaseModel):
    """Typed user message submission with explicit delivery intent."""

    parts: list[Part] = Field(default_factory=list)
    text: Optional[str] = None
    model: Optional[ModelRef] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    client_message_id: str = ""
    idempotency_key: str = ""
    delivery: Literal["start", "steer", "auto"] = "auto"
    behavior: MessageBehavior = Field(default_factory=MessageBehavior)
    output: Optional[OutputRequest] = None
    #: The most seconds the run this message starts may take, everything it starts
    #: included (``gact.run_clock``). Ignored on a message that steers a running turn.
    timeout_s: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    #: The W3C trace context of the program that sends the message: the spans of the run it
    #: starts are exported under it (``gact.run_trace``). Ignored on a steering message.
    traceparent: Optional[str] = None

    @field_validator("traceparent")
    @classmethod
    def _w3c_traceparent(cls, value: str | None) -> str | None:
        if value is not None:
            parse_traceparent(value)
        return value

    @model_validator(mode="before")
    @classmethod
    def _no_turn_agent_override(cls, data: Any) -> Any:
        """The per-turn agent override is gone: a ``summon`` part starts a subagent."""

        if isinstance(data, dict) and ({"agent", "agent_id"} & set(data)):
            raise ValueError(
                "agent and agent_id are no longer accepted: send a summon part "
                '({"type": "summon", "target_kind": "subagent", "target": <name>})'
            )
        return data

    def extract_text(self) -> str:
        """Return ordered text parts, falling back to the legacy text field."""

        text_parts = [part.text for part in self.parts if part.type == "text" and part.text]
        return "\n".join(text_parts).strip() if text_parts else self.text or ""

    def image_parts(self) -> list[Part]:
        """Return image parts supplied in this message."""

        return [part for part in self.parts if part.type == "image"]

    def resource_parts(self) -> list[Part]:
        """Return immutable workspace resource references supplied in this message."""

        return [part for part in self.parts if part.type == "resource_ref"]


class PostMessageResponse(BaseModel):
    """Immediate durable acceptance for a submitted user message.

    ``state`` has exactly two reachable values. ``queued`` was never produced:
    POST /messages either starts a turn or accepts a pending steer, and it must
    NOT quietly enqueue a future message behind the user's back — the durable
    queue is its own explicit surface (``POST .../queued-messages``). An
    unreachable wire value is a promise a client can wait forever for, so it is
    gone rather than left as decoration.
    """

    message_id: str
    accepted_at: str
    delivery: Literal["start", "steer", "auto"] = "auto"
    state: Literal["started", "pending_steer"] = "started"
    effective_model: ModelRef = Field(default_factory=ModelRef)
    behavior: MessageBehavior = Field(default_factory=MessageBehavior)
    idempotent_replay: bool = False
    task_handle: str | None = None
