"""Stored permission rules this CLIO does not know in full, most often a newer CLIO's.

What is not known of a rule can only have narrowed it. So a rule that allows is not in force: the
person is asked as if it were not there. One that denies or asks applies without that field, which
blocks or asks at least as often as its author meant. A rule of a scope, action or kind this CLIO
does not have is not in force either. Each stays in the file as it was written
(:func:`for_the_file`), and the list of rules says which are not in force and why
(:func:`not_applied_views`).
"""

from __future__ import annotations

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


def why_not_applied(row: Mapping[str, Any]) -> str:
    """Why the stored rule ``row`` is not in force because of what is not known of it; else empty."""

    for name, words in (("scope", SCOPES), ("action", POLICY_ACTIONS)):
        if (word := _word(row, name)) is not None and word not in words:
            return f"{NOT_APPLIED}: its {name} {word!r} is not known"
    kind = row.get("kind")
    if isinstance(kind, str) and kind.strip() not in VALID_KINDS:
        return f"{NOT_APPLIED}: its kind {kind!r} is not known"
    unknown = unknown_fields(row)
    if unknown and _word(row, "action") in POLICY_ALLOWING:
        return f"{NOT_APPLIED}: it allows only under {', '.join(unknown)}, which is not known"
    return ""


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
    """:func:`not_applied` as the list of rules shows them: each with its id and why."""

    from clio_agent.gact.runtime.policy_rules import rule_view  # noqa: PLC0415 - import cycle

    return [{**rule_view(row), "not_applied": why_not_applied(row)} for row in not_applied(path)]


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
            if rule_id(row) != without:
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
    "known_part",
    "not_applied",
    "not_applied_views",
    "stored_rows",
    "why_not_applied",
]
