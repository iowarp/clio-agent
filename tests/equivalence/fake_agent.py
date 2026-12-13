"""A scripted stand-in for ClioAgent: answers without a model and records calls."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class FakePrediction:
    answer: str
    selected_expert: str = ""
    routing_rationale: str = ""
    route_source: str = ""
    route_reason: str = ""
    error_info: dict[str, Any] | None = None


class FakeClioAgent:
    """Minimal stand-in for ClioAgent. Records invocations so tests
    can assert on them without a real LM."""

    _routing_mode_override: Any
    _provider_config: Any

    def __init__(
        self,
        answer: str = "hello from fake",
        selected_expert: str = "code_expert",
        routing_rationale: str = "matched coding keywords",
        route_source: str = "dspy",
        route_reason: str = "planner selected code expert",
        error_info: dict[str, Any] | None = None,
        raise_on_forward: bool = False,
    ) -> None:
        self.answer = answer
        self.selected_expert = selected_expert
        self.routing_rationale = routing_rationale
        self.route_source = route_source
        self.route_reason = route_reason
        self.error_info = error_info
        self.raise_on_forward = raise_on_forward
        self.calls: list[tuple[str, str]] = []

    def forward(self, question: str, session_id: str) -> Any:
        self.calls.append((question, session_id))
        if self.raise_on_forward:
            raise RuntimeError("simulated agent failure")
        return FakePrediction(
            answer=self.answer,
            selected_expert=self.selected_expert,
            routing_rationale=self.routing_rationale,
            route_source=self.route_source,
            route_reason=self.route_reason,
            error_info=self.error_info,
        )
