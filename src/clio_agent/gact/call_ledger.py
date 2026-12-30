"""The record of what happened to a tool call before it ran.

The conversation's ``tool_call`` part shows the arguments that ran. Its metadata says how they
came to be, in the keys below, each there only when it says something:

* ``original_input``: the arguments as they were first written, when something changed them;
* ``changed_by``: who changed or answered the call, in order: hook ids (``<plugin>.<name>``, or
  that of a ``hooks.json`` entry), and :data:`PERSON` for a person who approved it with a
  change of their own;
* ``hooks``: a row for each hook that did something, or tried to;
* ``answers``: what the person, the reviewer or the approval mode said about the call;
* ``replaced_by``: the plugin's tool that ran in the place of the one the agent called.

The permission gate writes it (:func:`record`) under the call's identity, and the observer puts
it on the part when the call starts. An answer that came while the call ran (a script's
approval) is on the ``tool_result`` part.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from clio_agent.tools.tool_observation import call_facts

__all__ = [
    "ORIGINAL_ARGS",
    "PERSON",
    "answer_of",
    "automatic_answer",
    "completed_fields",
    "original_args",
    "record",
    "record_replacement",
    "started_fields",
]

#: In a row of ``tools_called``: the arguments as they were first written.
ORIGINAL_ARGS = "original_args"
#: In ``changed_by``: the person changed the call when they approved it.
PERSON = "person"
#: What a hook did that makes the call another one, in the words of the actions.
_CHANGES = frozenset({"change", "answer"})
_ABOUT_HOOK = "hook"


def answer_of(row: Mapping[str, Any]) -> dict[str, Any]:
    """The answer a settled permission row holds."""

    from clio_agent.gact.hook_question import choices_of  # noqa: PLC0415 - import cycle
    from clio_agent.gact.runtime.grants import GRANTOR_USER  # noqa: PLC0415

    grantor = str(row.get("grantor") or "")
    choices = choices_of(row)
    return {
        "permission_id": str(row.get("id") or ""),
        "about": _ABOUT_HOOK if choices else str(row.get("kind") or "call"),
        "action": str(row.get("action") or "deny"),
        "by": PERSON if grantor == GRANTOR_USER else grantor,
        **({"choices": choices} if choices else {}),
        **({"comment": str(row["comment"])} if row.get("comment") else {}),
    }


def automatic_answer(
    questions: Iterable[Mapping[str, Any]], action: str, reason: str
) -> dict[str, Any]:
    """The answer nobody gave: the approval mode's, or the one a hook gave for an empty room."""

    from clio_agent.gact.hook_question import choices_of, one_yes  # noqa: PLC0415

    rows = list(questions)
    chosen = one_yes(rows) if action == "allow" else {}
    return {
        "about": _ABOUT_HOOK,
        "action": action,
        "by": "policy",
        "reason": reason,
        "choices": choices_of({"hook": {"questions": rows}, "choices": chosen}),
    }


def record(
    *,
    original: Mapping[str, Any],
    changed: bool,
    hooks: Iterable[Mapping[str, Any]],
    answers: Iterable[Mapping[str, Any]],
    by_person: bool,
) -> None:
    """Keep what the gate decided on, for the call that is judged here.

    Args:
        original: The arguments the call was asked with.
        changed: Whether it runs with others.
        hooks: The record of each hook that saw it.
        answers: What was answered about it.
        by_person: The person who approved it changed or answered it.
    """

    facts = call_facts()
    if facts is None:  # an agent outside CLIO asks about a call of its own
        return
    hooks = list(hooks)
    if changed:
        facts.setdefault("original_input", dict(original))
    who = [str(row["hook"]) for row in hooks if _CHANGES & set(row["applied"])]
    facts.setdefault("changed_by", []).extend([*who, *([PERSON] if by_person else [])])
    facts.setdefault("hooks", []).extend(
        row for row in hooks if set(row["returned"]) - {"allow"} or row.get("failure")
    )
    facts.setdefault("answers", []).extend(dict(answer) for answer in answers)


def record_replacement(plugin: str, tool: str) -> None:
    """Say that the tool ``tool`` of ``plugin`` runs in the place of the one that was called."""

    if (facts := call_facts()) is not None:
        facts["replaced_by"] = {"plugin": plugin, "tool": tool}


def started_fields(name: str) -> dict[str, Any]:
    """The record of the call of ``name`` that starts here."""

    facts = call_facts()
    if facts is None:
        return {}
    facts["told"] = len(facts.get("answers") or ())
    kept: dict[str, Any] = {
        key: list(facts[key]) for key in ("changed_by", "hooks", "answers") if facts.get(key)
    }
    if (original := _original(name, facts)) is not None:
        kept["original_input"] = original
    if replaced := facts.get("replaced_by"):
        kept["replaced_by"] = replaced
    return kept


def original_args(name: str) -> dict[str, Any]:
    """:data:`ORIGINAL_ARGS` for a row of ``tools_called``, when something changed the call."""

    original = _original(name, call_facts() or {})
    return {} if original is None else {ORIGINAL_ARGS: original}


def _original(name: str, facts: Mapping[str, Any]) -> dict[str, Any] | None:
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415 - import cycle
        bounded_tool_call_input,
    )
    from clio_agent.tools.view_only_results import recorded_arguments  # noqa: PLC0415

    original = facts.get("original_input")
    if original is None:
        return None
    return bounded_tool_call_input(name, recorded_arguments(original))


def completed_fields() -> dict[str, Any]:
    """The answers that came while the call ran."""

    facts = call_facts() or {}
    later = list(facts.get("answers") or ())[facts.get("told", 0) :]
    return {"answers": later} if later else {}
