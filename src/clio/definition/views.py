"""``tabs``, ``viewers`` and ``data``: the pages of a plugin and what they read
(:mod:`clio.views`)."""

from __future__ import annotations

from typing import Any

from clio.definition import PLUGIN, declared, refuse
from clio.definition._lists import at, counted, function_at, merged, parts_of
from clio.views import DataSpec, Tab, Viewer

ATTRIBUTES = {
    "tabs": "pages beside the conversation (`Tab`)",
    "viewers": "pages that open files (`Viewer`)",
    "data": "functions a page reads (`@view_data`)",
}
APPLIES_TO = PLUGIN
HOLDS = (Tab, Viewer, DataSpec)
_WHAT = {
    "tabs": (Tab, "Tab"),
    "viewers": (Viewer, "Viewer"),
    "data": (DataSpec, "@view_data function"),
}


def _id(entry: Tab | Viewer) -> str:
    return entry.id


def _name(entry: DataSpec) -> str:
    return entry.name


def check(owner: type, name: str, value: Any) -> None:
    """Each entry is of its list's kind. One id names one view, whether tab or viewer."""

    holds, what = _WHAT[name]
    parts_of(owner, name, value, holds, what, _name if holds is DataSpec else _id)
    if holds is DataSpec:
        return
    tabs = merged(owner, "tabs", _id) if _listed(owner, "tabs") else []
    viewers = merged(owner, "viewers", _id) if _listed(owner, "viewers") else []
    if both := {tab.id for tab in tabs} & {viewer.id for viewer in viewers}:
        raise refuse(
            owner, f"{owner.__name__} has a tab and a viewer with the id {sorted(both)[0]!r}"
        )
    if len(pages := [tab.id for tab in tabs if tab.navigation]) > 1:
        raise refuse(
            owner, f"{owner.__name__}.tabs has {len(pages)} pages in the left bar; a plugin has one"
        )


def _listed(owner: type, name: str) -> bool:
    """Whether every class of the chain gives ``name`` a list of the right things: ``check``
    of the other attribute says so when one does not."""

    holds, _what = _WHAT[name]
    return all(
        isinstance(entries, list | tuple) and all(isinstance(entry, holds) for entry in entries)
        for _klass, entries in declared(owner, name)
    )


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each tab, viewer or data function."""

    if name == "data":
        rows = [
            {
                "kind": "data",
                "name": entry.name,
                "description": entry.description,
                **function_at(owner, entry.function),
            }
            for entry in merged(owner, name, _name)
        ]
    elif name == "tabs":
        rows = [
            {
                "kind": "tab",
                **_shared(owner, entry),
                "page": entry.page,
                "resource": entry.resource,
                "server": entry.server,
                "navigation": entry.navigation,
                "links": list(entry.links),
                "sources": {scheme: rows.name for scheme, rows in entry.sources.items()},
            }
            for entry in merged(owner, name, _id)
        ]
    else:
        rows = [
            {
                "kind": "viewer",
                **_shared(owner, entry),
                "files": list(entry.files),
                "companions": list(entry.companions),
                "page": entry.page,
                "edits": entry.edits,
                "default": entry.default,
            }
            for entry in merged(owner, name, _id)
        ]
    return {"parts": rows}


def _shared(owner: type, view: Tab | Viewer) -> dict[str, Any]:
    return {
        "name": view.id,
        "title": view.title.strip(),
        "titles": {tag: text.strip() for tag, text in view.titles.items()},
        "icon": view.icon,
        **at(owner, view._place),
    }


def describe(owner: type) -> str:
    """For the banner."""

    counts = (
        counted(merged(owner, "tabs", _id), "tab"),
        counted(merged(owner, "viewers", _id), "viewer"),
    )
    return ", ".join(filter(None, counts))
