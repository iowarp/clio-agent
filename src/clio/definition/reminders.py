"""``reminders``: texts the agent is given at a moment of its work (:class:`clio.Reminder`)."""

from __future__ import annotations

from typing import Any

from clio.definition import PLUGIN, Sink
from clio.definition._lists import at, counted, merged, parts_of
from clio.reminder import Reminder

ATTRIBUTES = {"reminders": "texts the agent is given at a moment of its work"}
APPLIES_TO = PLUGIN
HOLDS = (Reminder,)


def _name(entry: Reminder) -> str:
    return entry.name


def check(owner: type, name: str, value: Any) -> None:
    """Each entry is a ``Reminder``, and no two share a name."""

    parts_of(owner, name, value, Reminder, "Reminder", _name)


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each reminder, with its text."""

    return {
        "parts": [
            {
                "kind": "reminder",
                "name": reminder.name,
                "event": str(reminder.event),
                "text": reminder.text,
                **at(owner, reminder._place),
            }
            for reminder in merged(owner, name, _name)
        ]
    }


def content(owner: type, sink: Sink) -> None:
    """Each reminder as the file a package has for it."""

    for reminder in merged(owner, "reminders", _name):
        sink.add(
            f"ai.iowarp.clio/injections/{reminder.name}.md",
            f"---\nname: {reminder.name}\nevent: {reminder.event}\n---\n{reminder.text}\n",
        )


def describe(owner: type) -> str:
    """For the banner."""

    return counted(merged(owner, "reminders", _name), "reminder")
