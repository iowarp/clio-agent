"""Reconstruct the ARC live-context plane from the durable Trace.

The Trace is the immutable source of truth; ARC is a derived, mutable view. Every
applied context op is logged as an ``arc.op`` event carrying the FULL segment
dicts it wrote and the ids it tombstoned, so the live segment set is replayable
from those events alone — no prior ARC state required. This is what lets ARC be
compacted freely (the Trace never loses anything) and backs the trace-audit
acceptance test.

Layering: this module is ``arc/``-only and operates on plain event dicts (already
read from the trace), so it never imports ``gact/``.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

import msgspec

from clio_agent.arc.schema import Segment

logger = logging.getLogger(__name__)

# Must match clio_agent.gact.app.ARC_OP_EVENT_TYPE (kept as a literal to avoid an
# arc -> gact import).
ARC_OP_EVENT_TYPE = "arc.op"


# A ``semantic_event`` segment's content is a semantic event the trace already holds as
# its own event, and clio-core holds the segment itself (the highway's source of
# truth), so its ``arc.op`` names it instead of copying it a third time (the copies were
# 21 of 31.6 MB of one session's trace). Replay skips these references.
REFERENCED_KINDS = frozenset({"semantic_event"})


def logs_context_op(scope: str) -> bool:
    """Whether a write to ``scope`` is logged as an ``arc.op``.

    ``arc.op`` replays the live context. The highway lanes (the ``_events`` chunks, the
    task lanes and content under ``_events/t``, message parts, state ops) are not
    context: clio-core holds them as the source of truth, and the trace already holds
    each semantic event, so their ``arc.op`` was a fourth copy and about 11 trace events
    per MCP call (P7, 2026-11-02). The working-set partitions (``_events/w``) are
    context and stay logged.
    """
    if scope == "_events":
        return False
    return not scope.startswith("_events/") or scope.startswith("_events/w")


def logged_segments(written: Iterable[Segment]) -> list[dict[str, Any]]:
    """The ``segments_written`` an ``arc.op`` carries: full dicts, references for events."""
    return [
        {
            "id": s.id,
            "kind": s.kind,
            "scope": s.scope,
            "logical_time": s.logical_time,
            "event_id": s.content.get("event_id", ""),
            "stored_in": "clio-core",
        }
        if s.kind in REFERENCED_KINDS
        else msgspec.to_builtins(s)
        for s in written
    ]
