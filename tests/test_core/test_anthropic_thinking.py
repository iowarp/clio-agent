"""Contract: how a Claude model is told how much to think, on the wire of the Messages API.

The API refuses a ``thinking`` a model does not take. The bodies are those the real engine
builds for a model made from a provider's settings; nothing is sent.
"""

from __future__ import annotations

import json
from importlib import import_module
from typing import Any

import pytest
from dspy.lm15 import ContinuationState, Message, Request, TextPart, ThinkingPart

from clio_agent.config import LMProviderConfig, create_lm
from clio_agent.lm.request_builder import sendable_lm_kwargs
from clio_agent.lm.request_config import config_from_lm_kwargs

THOUGHT = ThinkingPart(
    text="",
    continuation=(ContinuationState("anthropic", "thinking_signature", {"signature": "s"}),),
)
SAID = (
    Message.user("One?"),
    Message(role="assistant", parts=(THOUGHT, TextPart(text="Two."))),
    Message.user("Three?"),
)


def wire(model: str, level: str | None) -> tuple[dict[str, Any], str]:
    """The body and the beta header of a request to ``model`` at ``level``."""

    lm = create_lm(
        LMProviderConfig(
            provider_id="anthropic",
            model=model,
            api_key="k",
            max_tokens=32000,
            thinking_level=level,
        )
    )
    engine = import_module("dspy._vendor.lm15.providers.anthropic").AnthropicLM(api_key="k")
    config = config_from_lm_kwargs(sendable_lm_kwargs(lm))
    built = engine.build_request(Request(model=model, messages=SAID, config=config), stream=True)
    return json.loads(built.body), dict(built.headers).get("anthropic-beta", "")


@pytest.mark.parametrize(
    ("model", "level", "kind", "effort"),
    [
        ("claude-opus-5-6", None, "adaptive", None),
        ("claude-opus-5-6", "xhigh", "adaptive", "xhigh"),
        ("claude-opus-5-6", "off", "adaptive", None),  # it always thinks
        ("claude-opus-7", "high", "adaptive", "high"),  # newer than anything CLIO knows
        ("claude-sonnet-5-5", "off", "between_tools", None),
        ("claude-haiku-5-5", "off", "disabled", None),
        ("claude-opus-5", "off", "disabled", None),
        ("claude-opus-4-8", "off", None, None),
        ("claude-haiku-4-5", "medium", "enabled", None),
    ],
)
def test_thinking_goes_as_the_model_takes_it(
    model: str, level: str | None, kind: str | None, effort: str | None
) -> None:
    body, betas = wire(model, level)
    thinking = body.get("thinking") or {}
    assert (thinking.get("type"), (body.get("output_config") or {}).get("effort")) == (kind, effort)
    assert body["max_tokens"] == 32000

    # The check of earlier thoughts is asked to drop what fails, where the model has it.
    checks = model not in ("claude-opus-5", "claude-opus-4-8", "claude-haiku-4-5")
    assert ("thinking-binding-controls-2026-08-01" in betas) is checks
    assert ("block_binding" in thinking) is (checks and kind == "adaptive")
    # With thinking off that cannot be asked, so no earlier thought is sent to such a model.
    sent = [block["type"] for block in body["messages"][1]["content"]]
    assert ("thinking" in sent) is (not checks or kind == "adaptive")
