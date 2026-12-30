"""The wire of ``hooks.json`` programs: the event on stdin, the answer in stdout.

The answer's keys are those :func:`~clio_agent.hooks._actions.read_returned` reads.
"""

from __future__ import annotations

import json
from dataclasses import fields
from typing import Any

from clio.hooks.events import AfterModelEvent, BeforeModelEvent, HookEvent
from clio_agent.hooks._events import event_to_json
from clio_agent.hooks._hook import annotations_of
from clio_agent.hooks._reasons import record_hook_reason

#: On every envelope, so that its form can change without breaking a program silently.
SCHEMA_VERSION = 1

#: Fields of an event that have a place of their own in the envelope.
_ELSEWHERE = {field.name for field in fields(HookEvent)} - {"answer"} | {"point"}

#: The decisions, the strictest last.
_STRICTNESS = ("allow", "modify", "synthesize", "ask", "defer", "deny")


def envelope(event: HookEvent, hook_id: str) -> dict[str, Any]:
    """What the program of ``hook_id`` reads about ``event``."""

    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "hook_id": hook_id,
        "hook_event_name": event.event,
        "session_id": event.session_id,
        "turn_id": event.turn_id,
        "cwd": event.cwd,
    }
    payload = dict(event.payload) if event.payload is not None else None
    if isinstance(event, BeforeModelEvent | AfterModelEvent) and payload is not None:
        body["model_request"] = payload.pop("request", None)
    elif event.tool_name is None and type(event) is not HookEvent:
        # The rest of the event by its own names. What programs always read stays as it was.
        typed = {key: value for key, value in event_to_json(event).items() if key not in _ELSEWHERE}
        payload = {**typed, **(payload or {})}
    said = {
        "tool_name": event.tool_name,
        "tool_input": dict(event.tool_input) if event.tool_input is not None else None,
        "tool_annotations": annotations_of(event),
        "prompt": event.prompt,
        "payload": payload or None,
    }
    return body | {key: value for key, value in said.items() if value is not None}


def read_answer(stdout: str, *, hook_id: str, event: str) -> dict[str, Any] | None:
    """The answer in what a program that exited 0 printed, or ``None``.

    A shell profile may print a banner first, which may be JSON too. So every JSON object is
    read, and one with a ``decision`` goes before one without. Of several with one, the
    strictest counts, so that a second ``allow`` cannot undo a ``deny``.
    """

    found = _objects(stdout)
    if not found:
        if stdout.strip():
            record_hook_reason("hook_unparseable_stdout", hook_id=hook_id, event=event)
        return None
    deciding = [row for row in found if "decision" in row]
    if len(deciding) < 2:
        return (deciding or found)[0]
    chosen = max(deciding, key=lambda row: _strictness(_decision(row)))
    record_hook_reason(
        "hook_multiple_stdout_objects",
        hook_id=hook_id,
        event=event,
        decisions=[_decision(row) for row in deciding],
        chosen=_decision(chosen),
    )
    return chosen


def _decision(row: dict[str, Any]) -> str:
    return str(row.get("decision") or "allow").lower()


def _strictness(decision: str) -> int:
    return _STRICTNESS.index(decision) if decision in _STRICTNESS else 0


def _objects(text: str) -> list[dict[str, Any]]:
    """Every JSON object in ``text`` that is not inside another."""

    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    at = text.find("{")
    while at != -1:
        try:
            value, length = decoder.raw_decode(text[at:])
        except json.JSONDecodeError:
            length = 1
        else:
            found.append(value)
        at = text.find("{", at + length)
    return found


__all__ = ["envelope", "read_answer"]
