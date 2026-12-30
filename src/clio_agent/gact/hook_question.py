"""What hooks ask the person about one call: the questions of its card, and their answers.

A call has one card, whatever the number of hooks that ask. The card is a permission request
with a ``hook`` object, whose ``questions`` give each hook's own words, the answers it offers
and which of them mean yes. An answer is ``allow`` or ``deny`` for the call, as on any card,
and may name the ``choices``: the answer to each question by its hook's id. The call runs only
when every question got a yes. A client that knows no choices answers with allow or deny, and
allow then is the first answer of each question that means yes.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from clio.hooks.actions import Ask, Defer
from clio_agent.gact.runtime.permission_actions import allows
from clio_agent.hooks._outcome import Taken

__all__ = [
    "InvalidChoice",
    "choices_of",
    "one_yes",
    "question_rows",
    "settled",
]

#: The answers of a question that names none, with the one that means yes first.
_YES_NO = ("Yes", "No")


class InvalidChoice(ValueError):
    """An answer the card does not offer, or one that contradicts the action beside it."""


def question_rows(asked: Iterable[Taken]) -> list[dict[str, Any]]:
    """The questions of hooks, as the card carries them.

    ``hook`` names the question too. A second one of the same hook has ``#2`` after its id.
    """

    rows: list[dict[str, Any]] = []
    for taken in asked:
        row, earlier = _row(taken), sum(1 for r in rows if r["hook"].split("#")[0] == taken.hook)
        rows.append({**row, "hook": f"{taken.hook}#{earlier + 1}"} if earlier else row)
    return rows


def _row(taken: Taken) -> dict[str, Any]:
    action = taken.action
    assert isinstance(action, (Ask, Defer))
    options = action.options if isinstance(action, Ask) else ()
    return {
        "hook": taken.hook,
        "plugin": taken.plugin,
        "title": taken.title,
        "question": action.question if isinstance(action, Ask) else action.reason,
        "options": list(options or _YES_NO),
        "approves": list(action.approves) if isinstance(action, Ask) and options else [_YES_NO[0]],
    }


def one_yes(questions: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """The answer to each question that means yes, when only yes was said."""

    return {str(row["hook"]): str(row["approves"][0]) for row in questions}


def _questions(row: Mapping[str, Any]) -> Sequence[Mapping[str, Any]]:
    hook = row.get("hook")
    return (hook.get("questions") or ()) if isinstance(hook, Mapping) else ()


def settled(
    row: Mapping[str, Any], action: str, choices: Mapping[str, Any] | None
) -> tuple[str, dict[str, str]]:
    """``(action, choices)`` of an answer to the card ``row``, with what it left out filled in.

    Raises:
        InvalidChoice: ``choices`` names no question of the card or no answer it offers, leaves
            the call undecided, or says something else than ``action``.
    """

    questions = _questions(row)
    if choices is not None and not isinstance(choices, Mapping):
        raise InvalidChoice("choices is a mapping of a hook's id to the answer to its question")
    given = {str(hook): str(choice) for hook, choice in (choices or {}).items()}
    offered = {str(q["hook"]): list(q["options"]) for q in questions}
    if unknown := sorted(set(given) - set(offered)):
        raise InvalidChoice(f"this card has no question of {', '.join(unknown)}")
    for hook, choice in given.items():
        if choice not in offered[hook]:
            raise InvalidChoice(
                f"{choice!r} is no answer to the question of {hook}: choose one of "
                f"{', '.join(offered[hook])}"
            )
    if not given:
        return action, one_yes(questions) if allows(action) else {}
    yes = {**(one_yes(questions) if allows(action) else {}), **given}
    refused = any(yes[str(q["hook"])] not in q["approves"] for q in questions if q["hook"] in yes)
    if not action:
        if not refused and set(yes) != set(offered):
            raise InvalidChoice("give an answer to every question, or say allow or deny")
        action = "deny" if refused else "allow"
    if allows(action) is refused:
        raise InvalidChoice(
            f"the action {action!r} and the chosen answers do not say the same: leave the action "
            "out to go by the answers"
        )
    return action, yes


def choices_of(row: Mapping[str, Any]) -> list[dict[str, str]]:
    """The questions of an answered card with what was chosen, for the call's record."""

    chosen = row.get("choices") or {}
    return [
        {
            "hook": str(q["hook"]),
            "question": str(q["question"]),
            "choice": str(chosen.get(q["hook"]) or ""),
        }
        for q in _questions(row)
    ]
