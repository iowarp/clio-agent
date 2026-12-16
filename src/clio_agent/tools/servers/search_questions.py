"""Turn search's person questions into MCP input-required rounds and back.

A search tool runs its body through :func:`answered_run`. When the body needs the
person (:class:`clio_agent.search.broker.AskPerson`) the tool returns an MCP
``InputRequiredResult``: one form question whose single choice field CLIO shows
as a choice question. The client asks the person and calls the tool again with
the answer; this module records it (for every waiting caller) and reruns the
body, which now finds the answer and continues. Search bodies decide before they
call a source, so a rerun never repeats a source call.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import mcp_types
from fastmcp import Context
from mcp.server.request_state import RequestStateSecurity

from clio_agent.search import broker
from clio_agent.search.reasons import note
from clio_agent.search.web import SearchFailure
from clio_agent.tools.result_errors import ToolFailure, mcp_tool_result
from clio_agent.tools.servers.web_limits import SEARCH_LIMITS

_FIELD = "choice"
_REQUEST = "search_decision"
_CLAIM = "ai.iowarp.clio/search-claim"

#: How long a question's round stays answerable. The MCP SDK seals each input-required
#: round with a 600 s expiry by default, so a person who answered after ten minutes got
#: "Invalid or expired requestState", a failed search, and the same question again: their
#: answer was lost (KiCad ledger KN9). CLIO never times a person out (rule 6); the SDK
#: requires a finite expiry, so the round lasts a week. A restart ends old rounds.
PERSON_ROUND_TTL_S = 7 * 24 * 3600


def person_round_security() -> RequestStateSecurity:
    """Request-state sealing for a server whose rounds wait on a person."""

    return RequestStateSecurity.ephemeral(ttl=PERSON_ROUND_TTL_S)


def request_key(topic: str) -> str:
    """The input key for ``topic``'s question, distinct per decision.

    One call can ask several questions in turn (decline Keenable, then Exa asks).
    MCP refuses an input key reused with different content, so each decision's
    question has its own key (2026-11-13: "Inline input identity was reused with
    changed content" left the second source unasked).
    """

    return f"{_REQUEST}:{topic}"


def input_required(decision: broker.Decision, lease: str) -> mcp_types.InputRequiredResult:
    """The MCP round that asks the person ``decision``."""

    values = [value for value, _ in decision.options]
    labels = [label for _, label in decision.options]
    field: dict[str, Any] = {
        "type": "string",
        "title": "Choice",
        "enum": values,
        "enumNames": labels,
    }
    if decision.default:
        field["default"] = decision.default  # what proceeding means, for a script run
    schema = {"type": "object", "properties": {_FIELD: field}, "required": [_FIELD]}
    request = mcp_types.ElicitRequest(
        params=mcp_types.ElicitRequestFormParams(message=decision.message, requested_schema=schema)
    )
    claim = {"topic": decision.topic, "lease": lease}
    return mcp_types.InputRequiredResult(
        input_requests={request_key(decision.topic): request},
        request_state=json.dumps(claim),
        _meta={_CLAIM: claim},
        result_type="input_required",
    )


def _refusal_value(topic: str) -> str:
    return broker.DECLINE if topic.startswith("approve:") else broker.STOP


def release_claim(meta: dict[str, Any] | None) -> None:
    """Release the live claim if dispatch, retry or cancellation ended the driver."""
    claim = (meta or {}).get(_CLAIM)
    if isinstance(claim, dict):
        topic, lease = claim.get("topic"), claim.get("lease")
        if isinstance(topic, str) and isinstance(lease, str) and lease:
            SEARCH_LIMITS.abandon(topic, lease)


def apply_responses(ctx: Context) -> None:
    """Record the person's answer carried by a retried call, if any."""

    responses = ctx.input_responses
    if not ctx.request_state:
        return
    claim = json.loads(ctx.request_state)
    topic = claim["topic"]
    answer = (responses or {}).get(request_key(topic))
    action = getattr(answer, "action", "")
    content = getattr(answer, "content", None) or {}
    value = str(content.get(_FIELD) or "") if isinstance(content, dict) else ""
    if action == "accept" and value:
        broker.apply_answer(topic, value)
    elif action == "decline":
        broker.apply_answer(topic, _refusal_value(topic))
    else:
        release_claim({_CLAIM: claim})
        raise SearchFailure("search_question_unanswered", topic, [])


async def answered_run(ctx: Context, body: Callable[[], Awaitable[dict[str, Any]]]) -> Any:
    """Run ``body``; return its result, a typed failure, or the person's question."""

    try:
        apply_responses(ctx)
        return mcp_tool_result(await body())
    except broker.AskPerson as ask:
        return input_required(ask.decision, ask.lease)
    except broker.WaitingForPerson as waiting:
        failure = note("search_waiting_for_person", detail=str(waiting))
        # Waiting on the person is the search's pending state, not a failed call.
        return {"ok": False, "error": failure.as_dict(), "notes": []}
    except SearchFailure as failure:
        return mcp_tool_result(failure.as_result())
    except ValueError as exc:
        return mcp_tool_result(
            ToolFailure(
                {
                    "ok": False,
                    "error": {"code": "invalid_arguments", "message": str(exc)},
                    "notes": [],
                }
            )
        )


__all__ = [
    "PERSON_ROUND_TTL_S",
    "answered_run",
    "apply_responses",
    "input_required",
    "person_round_security",
]
