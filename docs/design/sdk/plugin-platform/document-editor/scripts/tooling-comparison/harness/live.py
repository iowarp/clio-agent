"""The real model, through the official SDK: the Messages API with tools, adaptive thinking, and a
stream read to its final message. This is the only file that uses the API key, which the SDK takes
from ANTHROPIC_API_KEY itself."""

from __future__ import annotations

import json

from .sandbox import ROOT

MAX_TOKENS = 64_000
#: Tokens of the tool definitions alone, by model, arm and format. Counted once.
COUNTS = ROOT / "results" / "definition-tokens.json"


class Live:
    def __init__(self, model: str, effort: str, system: str, tools: list[dict], arm: str, format: str) -> None:
        import anthropic

        self.client = anthropic.Anthropic(max_retries=5)
        self.model, self.effort, self.system = model, effort, system
        self.tools = [{**t, "eager_input_streaming": True} for t in tools]
        self.key = f"{model}/{arm}/{format}"

    def turn(self, messages: list[dict]) -> dict:
        # `fallbacks` is left out on purpose: another model's answer would be measured as this one's.
        # Every turn is appended and sent back unchanged, so thinking blocks and the cache stay valid.
        for attempt in range(3):
            try:
                with self.client.messages.stream(
                    model=self.model,
                    max_tokens=MAX_TOKENS,
                    system=self.system,
                    tools=self.tools,
                    messages=messages,
                    thinking={"type": "adaptive"},
                    output_config={"effort": self.effort},
                    cache_control={"type": "ephemeral"},
                ) as stream:
                    message = stream.get_final_message()
                break
            except ValueError:
                # A tool input that is no JSON at all; the SDK raises before the call has an id to answer.
                if attempt == 2:
                    raise
        return {
            "content": message.content,
            "text": "\n".join(b.text for b in message.content if b.type == "text").strip(),
            "calls": [{"id": b.id, "name": b.name, "input": b.input} for b in message.content if b.type == "tool_use"],
            "stop": message.stop_reason,
            "usage": {
                name: getattr(message.usage, name)
                for name in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
            },
        }

    def saw(self, results: list[dict]) -> None:
        pass

    def definition_tokens(self) -> int:
        counts = json.loads(COUNTS.read_text()) if COUNTS.exists() else {}
        if self.key not in counts:
            ask = [{"role": "user", "content": "x"}]
            whole = self.client.messages.count_tokens(model=self.model, messages=ask, tools=self.tools).input_tokens
            bare = self.client.messages.count_tokens(model=self.model, messages=ask).input_tokens
            counts[self.key] = whole - bare
            COUNTS.parent.mkdir(exist_ok=True)
            COUNTS.write_text(json.dumps(counts, indent=1))
        return counts[self.key]
