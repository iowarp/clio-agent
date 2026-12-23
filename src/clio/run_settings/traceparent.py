"""``traceparent``: the trace of the program that runs the agent.

With it, or in an open OpenTelemetry span, a server that exports telemetry puts the run's
spans under the caller's. ``result.trace_id`` names the trace either way.
"""

from __future__ import annotations

from typing import Any

SETTINGS = {"traceparent": "the caller's trace (W3C traceparent) the run's spans go under"}


def check(name: str, value: Any) -> str:
    from clio_agent.traceparent import parse_traceparent  # noqa: PLC0415

    if not isinstance(value, str):
        raise TypeError(f"{name} takes text; got {value!r}")
    parse_traceparent(value)
    return value


def message_fields(given: dict[str, Any]) -> dict[str, Any]:
    from clio_agent.client.trace_context import current_traceparent  # noqa: PLC0415

    # ``None`` asks for a trace of the run's own.
    parent = given["traceparent"] if "traceparent" in given else current_traceparent()
    return {"traceparent": parent} if parent else {}


__all__ = ["SETTINGS"]
