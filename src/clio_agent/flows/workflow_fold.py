"""Declaration-order fold of a workflow's child ``workflow_state``.

A gather merges in call order because the call list is the program. A workflow's
steps finish in an order replay will not repeat, so the fold walks the definition
instead. The winner of a key is the later step in that definition. A conflict
event names the same handles either way the children finished, which is what
replay needs in order to record the event once.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

STALL_STEP_TIMEOUT = "step_timeout"
STALL_TIMEOUT_REQUIRES_TASK = "timeout_requires_task"
#: The run ran out of work with a step still pending: nothing it waits on can complete.
STALL_STEP_UNREACHABLE = "step_unreachable"


def cancellation_is_deadline(
    cancellation_requested_at: str | None, execution_deadline: str | None
) -> bool:
    """A deadline cancel is the child ending at or after the deadline it was given.

    A person cancelling before that instant is a cancellation. The workflow ends
    ``cancelled`` for that, and offers a deadline to the editors as a failed step.
    """

    return bool(
        cancellation_requested_at
        and execution_deadline
        and cancellation_requested_at >= execution_deadline
    )


def fold_workflow_state(
    results: list[Any],
    indexes: list[int] | None = None,
    names: list[str] | None = None,
) -> tuple[dict[str, Any], dict[str, str], list[dict[str, Any]]]:
    """Fold ``workflow_state`` in the order given. ``indexes`` are definition positions.

    ``results`` must already be in definition order. Each returned row records a
    key a later step replaced, using the winner's definition index so the row
    does not depend on which child finished first.
    """

    state: dict[str, Any] = {}
    sources: dict[str, str] = {}
    source_names: dict[str, str] = {}
    conflicts: list[dict[str, Any]] = []
    for position, value in enumerate(results):
        sections = getattr(value, "workflow_state", None)
        if not isinstance(sections, Mapping) or not sections:
            continue
        handle = str(getattr(value, "handle", "") or "")
        step_name = str(names[position]) if names is not None and position < len(names) else ""
        index = indexes[position] if indexes is not None else position
        for key, section in sections.items():
            if key in state and state[key] != section:
                earlier_step = source_names.get(key, "")
                entry: dict[str, Any] = {
                    "key": str(key),
                    "earlier": sources.get(key, ""),
                    "later": handle,
                    "index": index,
                    "earlier_value": state[key],
                    "later_value": section,
                }
                if earlier_step:
                    entry["earlier_step"] = earlier_step
                if step_name:
                    entry["later_step"] = step_name
                conflicts.append(entry)
            state[key] = section
            sources[key] = handle
            source_names[key] = step_name
    return state, sources, conflicts


def deadline_cancelled(history: Any, handle: str) -> bool:
    """Whether this child was cancelled by the deadline stored on its assignment."""

    task = history.task_snapshot(handle)
    if task is None or not task.cancellation_requested_at or task.details is None:
        return False
    from clio_agent.arc.task_types import AssignmentDetails  # noqa: PLC0415

    details = AssignmentDetails.model_validate(history.read_content(task.details))
    return cancellation_is_deadline(task.cancellation_requested_at, details.execution_deadline)
