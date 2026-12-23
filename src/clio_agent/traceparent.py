"""The trace of the program that asked for a run: a W3C ``traceparent``, read and written."""

from __future__ import annotations

import re
from dataclasses import dataclass

_TRACEPARENT = re.compile(
    r"(?!ff)[0-9a-f]{2}-(?P<trace>(?!0{32})[0-9a-f]{32})-(?P<span>(?!0{16})[0-9a-f]{16})"
    r"-[0-9a-f]{2}"
)


@dataclass(frozen=True)
class TraceParent:
    """A span of another program that CLIO's spans go under."""

    trace_id: str
    span_id: str


def parse_traceparent(text: str) -> TraceParent:
    """``text`` as a trace and a span.

    Raises:
        ValueError: It is not a W3C ``traceparent``.
    """

    found = _TRACEPARENT.fullmatch(text) if isinstance(text, str) else None
    if found is None:
        raise ValueError(
            "traceparent takes a W3C trace context, such as "
            f"'00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'; got {text!r}"
        )
    return TraceParent(found["trace"], found["span"])


__all__ = ["TraceParent", "parse_traceparent"]
