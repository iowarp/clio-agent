"""Public response parts carried by a conversation assignment's durable result.

The final prediction is a value, not a transcript: asynchronous arrivals can make
an agent follow a substantial response with an addendum. Preserve both without
rewriting the final value or forwarding provider reasoning and tool payloads.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from clio_agent.gact.parts import Part
from clio_agent.hooks.subagents import CHANGED_KEY

if TYPE_CHECKING:
    from clio_agent.arc.task_types import AssignmentDetails

_PUBLIC_METADATA = frozenset(
    {"signature_field_name", "revises", "revised_by", "reason", "superseded_by"}
)


def response_parts(parts: Iterable[Part], agent_ids: Iterable[str]) -> list[dict[str, Any]]:
    """Project the responder's authored text, in order, with revision identities.

    Superseded parts remain inspectable. A consumer presenting the current public
    response must respect ``superseded_by``. Private thinking, child-agent prose,
    tool results and runtime notices are not the responder's authored response.
    """

    authors = set(agent_ids)
    return [
        {
            "id": part.id,
            "type": "text",
            "agent_id": part.agent_id,
            "text": part.text,
            "metadata": {
                key: value for key, value in part.metadata.items() if key in _PUBLIC_METADATA
            },
        }
        for part in parts
        if part.type == "text" and part.agent_id in authors and part.text
    ]


def merge_response_parts(
    earlier: list[dict[str, Any]], later: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Retain parts across a yield/resume, identifying repeated parts by id."""

    by_id = {part["id"]: part for part in [*earlier, *later]}
    return list(by_id.values())


def assignment_failure(
    history: Any, details: AssignmentDetails, error: dict[str, Any], outputs: Any
) -> dict[str, Any]:
    """A failed turn's error, with the tool calls the assignment made before it failed.

    The error is the outcome; the calls are its work record. A child whose calls were
    denied and that then ended without an answer (``empty_response``) is reported with
    those calls, so its parent reads the denials, not only "no output" (#1971).
    """

    merged = assignment_outputs(history, details, outputs)
    calls = merged.get("tools_called") if isinstance(merged, dict) else None
    if not calls or "tools_called" in error:
        return error
    return {**error, "tools_called": calls}


def assignment_outputs(history: Any, details: AssignmentDetails, outputs: Any) -> Any:
    """A turn's outputs, retaining earlier tool calls and public response parts.

    An assignment can span turns: a child that yields on a question resumes once it is
    answered. An editor's proposals and authored evidence from before that yield
    still reach the caller. The final value remains the completing turn's answer.
    """

    if not details.last_output or not isinstance(outputs, dict):
        return outputs
    earlier = history.read_content(details.last_output)
    if not isinstance(earlier, dict):
        return outputs
    merged = dict(outputs)
    if calls := earlier.get("tools_called"):
        merged["tools_called"] = [*calls, *(outputs.get("tools_called") or [])]
    # A behavior that changed the answer changed all of it: what came before stays out.
    if (parts := earlier.get("response_parts")) and not outputs.get(CHANGED_KEY):
        merged["response_parts"] = merge_response_parts(parts, outputs.get("response_parts") or [])
    return merged if merged != outputs else outputs
