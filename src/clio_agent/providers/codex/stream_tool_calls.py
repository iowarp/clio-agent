"""Keep completed Codex tool arguments when the wire coalesces fragment events."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from typing import Any

from dspy.lm15 import StreamDeltaEvent, ToolCallDelta, TransportError


class ToolCallAssembler:
    """Reconcile argument fragments with the backend's authoritative completed item."""

    def __init__(self) -> None:
        self.arguments: dict[int, str] = {}
        self.headers: dict[int, tuple[str, str]] = {}

    def stream(self, events: Iterable[Any]) -> Iterator[Any]:
        """Preserve full final arguments without duplicating streamed fragments or calls."""
        for part in events:
            delta = getattr(part, "delta", None)
            if isinstance(delta, ToolCallDelta):
                self.arguments[delta.part_index] = (
                    self.arguments.get(delta.part_index, "") + delta.input
                )
                if delta.id is not None and delta.name is not None:
                    self.headers[delta.part_index] = (delta.id, delta.name)
            if getattr(part, "type", "") == "end":
                data = getattr(part, "provider_data", None) or {}
                for index, item in enumerate(data.get("output") or []):
                    if isinstance(item, dict) and item.get("type") == "function_call":
                        header = (
                            str(item.get("call_id") or item.get("id") or ""),
                            str(item.get("name") or ""),
                        )
                        if index in self.headers and self.headers[index] != header:
                            raise TransportError(
                                "Codex final tool identity disagrees with its stream"
                            )
                        self.headers[index] = header
                        yield from self._complete(index, item.get("arguments"))
            yield part

    def _complete(self, index: int, final: Any) -> list[Any]:
        if not isinstance(final, str):
            raise TransportError("Codex completed tool arguments are not a JSON string")
        try:
            value = json.loads(final)
        except json.JSONDecodeError as exc:
            raise TransportError("Codex completed tool arguments are invalid JSON") from exc
        if not isinstance(value, dict):
            raise TransportError("Codex completed tool arguments must be an object")
        current = self.arguments.get(index, "")
        if final.startswith(current):
            suffix = final[len(current) :]
        else:
            try:
                equivalent = json.loads(current) == value
            except json.JSONDecodeError:
                equivalent = False
            if not equivalent:
                raise TransportError(
                    "Codex completed tool arguments disagree with streamed fragments"
                )
            suffix = ""
        if not suffix:
            return []
        self.arguments[index] = final
        identity, name = self.headers[index]
        return [
            StreamDeltaEvent(
                delta=ToolCallDelta(part_index=index, id=identity, name=name, input=suffix)
            )
        ]
