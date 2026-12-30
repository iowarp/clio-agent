"""``flows``: programs that decide what a message runs (:class:`clio.Flow`).

A flow runs in CLIO's own process, so a script cannot bring one. In a plugin it is in a module
of its own beside ``plugin.py``.
"""

from __future__ import annotations

from typing import Any

from clio.definition import PLUGIN, Sink, refuse
from clio.definition._lists import a_list, class_at, counted, merged, unique, wrong
from clio.errors import PluginProblem
from clio.flow import Flow

ATTRIBUTES = {"flows": "`Flow` classes an agent can run on"}
APPLIES_TO = PLUGIN
HOLDS = (Flow,)


def _id(entry: type[Flow]) -> str:
    return entry.id


def check(owner: type, name: str, value: Any) -> None:
    """Each entry is a ``Flow`` class with an id."""

    entries = a_list(owner, name, value, "Flow classes")
    for entry in entries:
        if not isinstance(entry, type) or not issubclass(entry, Flow) or entry is Flow:
            raise wrong(owner, name, entry, "which is not a Flow class")
        if not isinstance(entry.id, str) or not entry.id:
            raise refuse(
                owner,
                f"{owner.__name__}.{name}: {entry.__name__} has no id.",
                fix='Write one in the class, such as id = "second-look".',
            )
    unique(owner, name, map(_id, entries), "flows with the id")


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each flow, with the drawing of what it does."""

    return {
        "parts": [
            {
                "kind": "flow",
                "name": flow.id,
                "description": flow.description or (flow.__doc__ or "").strip(),
                "shape": flow.shape,
                **class_at(owner, flow),
            }
            for flow in merged(owner, name, _id)
        ]
    }


def content(owner: type, sink: Sink) -> None:
    """Refuse one: it runs in CLIO's process."""

    for flow in merged(owner, "flows", _id):
        raise refuse(
            owner,
            f"{owner.__name__}.flows has {flow.__name__}, which runs in CLIO's own process, so a "
            "script cannot bring it.",
            problem=PluginProblem.part_needs_installing,
            fix="Install the plugin, and name it in the agent's plugins.",
        )


def describe(owner: type) -> str:
    """For the banner."""

    return counted(merged(owner, "flows", _id), "flow")
