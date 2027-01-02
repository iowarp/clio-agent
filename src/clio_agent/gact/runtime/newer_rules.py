"""Stored permission rules this CLIO does not know in full, most often a newer CLIO's.

What is not known of a rule can only have narrowed it. So a rule that allows is not in force: the
person is asked as if it were not there. One that denies or asks applies without that field, which
blocks or asks at least as often as its author meant. A rule of a scope, action or kind this CLIO
does not have is not in force either. Each stays in the file as it was written
(:func:`for_the_file`), and the list of rules says which are not in force and why
(:func:`not_applied_views`).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from clio_agent.gact.runtime.grant_resolver import _VALID_KINDS as VALID_KINDS
from clio_agent.gact.runtime.permission_actions import POLICY_ACTIONS, POLICY_ALLOWING
from clio_agent.gact.runtime.policy_fields import unknown_fields

SCOPES = frozenset({"session", "workspace"})
NOT_APPLIED = "Written by a newer CLIO; not applied here"


def _word(row: Mapping[str, Any], name: str) -> str | None:
    value = row.get(name)
    return value.strip().lower() if isinstance(value, str) else None


def keeps_from_applying(row: Mapping[str, Any]) -> list[str]:
    """The fields of the stored rule ``row`` that this CLIO does not know enough of to apply it."""

    found = [
        name
        for name, words in (("scope", SCOPES), ("action", POLICY_ACTIONS))
        if (word := _word(row, name)) is not None and word not in words
    ]
    kind = row.get("kind")
    if isinstance(kind, str) and kind.strip() not in VALID_KINDS:
        found.append("kind")
    if _word(row, "action") in POLICY_ALLOWING:
        found += unknown_fields(row)
    return found


def why_not_applied(row: Mapping[str, Any]) -> str:
    """Why the stored rule ``row`` is not in force because of what is not known of it; else empty."""

    found = [f"{name} {json.dumps(row[name], default=str)}" for name in keeps_from_applying(row)]
    return f"{NOT_APPLIED}: this one does not know {', '.join(found)}" if found else ""


def stored_id(row: Mapping[str, Any]) -> str:
    """The id of a rule that is not in force: never that of a rule that is, which may say the
    same but for what is not known."""

    said = json.dumps(row, sort_keys=True, default=str)
    return "stored_" + hashlib.sha256(said.encode()).hexdigest()[:20]


def known_part(row: Mapping[str, Any]) -> dict[str, Any]:
    """``row`` without the fields no rule has."""

    unknown = set(unknown_fields(row))
    return {key: value for key, value in row.items() if key not in unknown}


def stored_rows(path: Path | None) -> list[dict[str, Any]]:
    """The rules in the file as they are written; none when it cannot be read."""

    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path is not None else {}
    except (OSError, ValueError):
        return []
    rows = data.get("policies") if isinstance(data, Mapping) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def not_applied(path: Path | None) -> list[dict[str, Any]]:
    """The stored rules that are not in force, as they are written."""

    return [row for row in stored_rows(path) if why_not_applied(row)]


def not_applied_views(path: Path | None) -> list[dict[str, Any]]:
    """:func:`not_applied` as the list of rules shows them: each with its id, why, and the names
    of the fields that are why."""

    return [
        {
            **row,
            "id": stored_id(row),
            "not_applied": why_not_applied(row),
            "unknown": keeps_from_applying(row),
        }
        for row in not_applied(path)
    ]


def for_the_file(
    rules: Iterable[Mapping[str, Any]], path: Path, *, without: str = ""
) -> list[dict[str, Any]]:
    """What to write for ``rules``: with them what the file says that is not known here.

    Args:
        rules: The rules in force.
        path: The file, as it is before the write.
        without: The id of a rule that is not in force and that the person takes out.
    """

    from clio_agent.gact.runtime.policy_rules import rule_id  # noqa: PLC0415 - import cycle

    kept: list[dict[str, Any]] = []
    more: dict[str, list[dict[str, Any]]] = {}
    for row in stored_rows(path):
        if why_not_applied(row):
            if stored_id(row) != without:
                kept.append(row)
        elif unknown := unknown_fields(row):
            more.setdefault(rule_id(known_part(row)), []).append({k: row[k] for k in unknown})
    written = []
    for rule in rules:
        fields = more.get(rule_id(rule))
        written.append({**rule, **(fields.pop(0) if fields else {})})
    return written + kept


__all__ = [
    "NOT_APPLIED",
    "for_the_file",
    "keeps_from_applying",
    "known_part",
    "not_applied",
    "not_applied_views",
    "stored_id",
    "stored_rows",
    "why_not_applied",
]
