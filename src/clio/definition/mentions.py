"""``mentions``: what a plugin adds to what ``@`` can name (:mod:`clio.mentions`)."""

from __future__ import annotations

from typing import Any

from clio.definition import PLUGIN
from clio.definition._lists import at, counted, merged, parts_of
from clio.mentions import Mention

ATTRIBUTES = {"mentions": "what `@` can name in the message box (`Mention`)"}
APPLIES_TO = PLUGIN
HOLDS = (Mention,)


def _id(entry: Mention) -> str:
    return entry.id


def check(owner: type, name: str, value: Any) -> None:
    """Each entry is a ``Mention``, with an id of its own."""

    parts_of(owner, name, value, Mention, "Mention", _id)


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each mention, with the names of its two data functions."""

    rows = [
        {
            "kind": "mention",
            "name": entry.id,
            "title": entry.title.strip(),
            "titles": {tag: text.strip() for tag, text in entry.titles.items()},
            "icon": entry.icon,
            "files": list(entry.files),
            "find": entry.find.name,
            "describe": entry.describe.name,
            **at(owner, entry._place),
        }
        for entry in merged(owner, name, _id)
    ]
    return {"parts": rows}


def describe(owner: type) -> str:
    """For the banner."""

    return counted(merged(owner, "mentions", _id), "mention")
