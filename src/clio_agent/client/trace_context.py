"""The caller's trace: what a run's message carries so its spans go under the caller's."""

from __future__ import annotations

import sys


def current_traceparent() -> str:
    """The W3C ``traceparent`` of the OpenTelemetry span this code runs in, or ``""``.

    OpenTelemetry is not a dependency. A span can only be open in a program that imported
    it, so a program that did not is not made to.
    """

    trace = sys.modules.get("opentelemetry.trace")
    if trace is None:
        return ""
    span = trace.get_current_span().get_span_context()
    if not span.is_valid:
        return ""
    return f"00-{span.trace_id:032x}-{span.span_id:016x}-{int(span.trace_flags):02x}"


__all__ = ["current_traceparent"]
