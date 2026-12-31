"""Change a part of a surface's components instead of sending them again.

``update_a2ui_components`` takes ``changes``: each names a component by ``id`` and one place
in it by ``path`` (a JSON Pointer, as ``update_a2ui_data_model`` uses for the data), and
gives a new ``value``, an exact ``old_string``/``new_string`` for a long text, or
``delete``. :func:`changed_components` applies them to the live definitions and returns the
whole of each component they touch, so everything after it (export, validation, the stored
definition) works as for a component sent whole.

A definition ``create_a2ui_surface`` refused is kept here with its surface id, for as long
as the server runs, so its fix is a change too: nothing of a refused definition is on
screen, and it leaves with the surface's creation. A server that restarted no longer has
it, and says the surface does not exist.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from clio_agent.gact.a2ui_producer._refusal import refusal
from clio_agent.tools.exact_replace import ExactReplaceError, replace_exact
from clio_agent.tools.file_diff import unified_file_diff

__all__ = [
    "CHANGES_ARG",
    "Changed",
    "RefusedDefinition",
    "changed_components",
    "forget_refused",
    "keep_refused",
    "refused_definition",
    "replaced_components",
]

#: The ``changes`` argument as the model is shown it.
CHANGES_ARG: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The component's id."},
            "path": {
                "type": "string",
                "description": "JSON Pointer inside it: /title, /layers/0/gridUri; /layers/- "
                "adds to a list.",
            },
            "value": {"description": "The new value there."},
            "old_string": {
                "type": "string",
                "description": "Instead of value: a passage that occurs once in the text there.",
            },
            "new_string": {"type": "string", "description": "What replaces old_string."},
            "delete": {"type": "boolean", "description": "Remove what is there."},
        },
        "required": ["id", "path"],
    },
    "description": "Parts to change; everything not named stays as it is.",
}

#: Refused definitions kept at once; the oldest leaves first.
_MAX_REFUSED = 32


@dataclass(frozen=True)
class RefusedDefinition:
    """What ``create_a2ui_surface`` was given for a surface it did not create."""

    components: list[dict[str, Any]]
    data_model: dict[str, Any] | None
    catalog_id: str


def _refused(app: Any) -> dict[tuple[str, str], RefusedDefinition]:
    kept = getattr(app.state, "a2ui_refused_definitions", None)
    if kept is None:
        kept = app.state.a2ui_refused_definitions = {}
    return kept


def keep_refused(app: Any, session_id: str, surface_id: str, definition: RefusedDefinition) -> None:
    """Keep the definition of a surface that was not created."""

    kept = _refused(app)
    kept.pop((session_id, surface_id), None)
    kept[session_id, surface_id] = definition
    while len(kept) > _MAX_REFUSED:
        kept.pop(next(iter(kept)))


def refused_definition(app: Any, session_id: str, surface_id: str) -> RefusedDefinition | None:
    """The definition last refused for this surface id, if it is still kept."""

    return _refused(app).get((session_id, surface_id))


def forget_refused(app: Any, session_id: str, surface_id: str) -> None:
    """The surface exists now (or its id is gone): drop what was refused for it."""

    _refused(app).pop((session_id, surface_id), None)


class _ChangeError(ValueError):
    """A change names a place the component does not have, or says two things."""


def _place(component: dict[str, Any], pointer: str) -> tuple[Any, str | int]:
    """The container that holds ``pointer``, and the key or index in it."""

    if not pointer.startswith("/") or pointer == "/":
        raise _ChangeError(f"path {pointer!r} must name a place inside the component, as /title")
    tokens = [token.replace("~1", "/").replace("~0", "~") for token in pointer.split("/")[1:]]
    holder: Any = component
    for depth, token in enumerate(tokens):
        last = depth == len(tokens) - 1
        at = "/" + "/".join(tokens[:depth])
        if isinstance(holder, dict):
            if last:
                return holder, token
            if token not in holder:
                raise _ChangeError(f"there is no {token!r} at {at} (it has {', '.join(holder)})")
            holder = holder[token]
        elif isinstance(holder, list):
            if last and token == "-":
                return holder, len(holder)
            if not token.isdigit() or int(token) >= len(holder):
                raise _ChangeError(f"{token!r} is no index of the {len(holder)} entries at {at}")
            if last:
                return holder, int(token)
            holder = holder[int(token)]
        else:
            raise _ChangeError(f"{at} is a value, with nothing inside it")
    raise AssertionError("a pointer always has a last token")


def _apply(component: dict[str, Any], change: Mapping[str, Any]) -> tuple[str, str]:
    """Make one change; what it replaced and what stands there now, for the person's view."""

    path = str(change.get("path") or "")
    holder, key = _place(component, path)
    # A model that fills every argument leaves those it does not use null, empty or false.
    asked = [name for name in ("old_string", "delete") if change.get(name)]
    if "value" in change and (change["value"] not in (None, "") or not asked):
        asked.append("value")
    if len(asked) != 1:
        raise _ChangeError("give exactly one of value, old_string (with new_string) or delete")
    if path == "/id":
        raise _ChangeError("a component's id cannot be changed")
    there = key in holder if isinstance(holder, dict) else int(key) < len(holder)
    before = _text(holder[key]) if there else ""
    if asked == ["value"]:
        value = copy.deepcopy(change["value"])
        if isinstance(holder, list) and not there:
            holder.append(value)
        else:
            holder[key] = value
        return before, _text(value)
    if not there:
        raise _ChangeError(f"there is nothing at {path}")
    if asked == ["delete"]:
        del holder[key]
        return before, ""
    if not isinstance(holder[key], str):
        raise _ChangeError(f"{path} is not a text; give its new value")
    old, new = str(change["old_string"]), str(change.get("new_string") or "")
    where = f"{path} of component {component.get('id')!r}"
    holder[key], _ = replace_exact(holder[key], old, new, where=where)
    return _text(old), _text(new) if new else ""


@dataclass(frozen=True)
class Changed:
    """The components a call touches, whole, and the change as a person reads it."""

    components: list[dict[str, Any]]
    diff: str


def changed_components(
    components: Sequence[Mapping[str, Any]], changes: Sequence[Any]
) -> Changed | dict[str, Any]:
    """Apply ``changes`` to the definitions they name.

    Args:
        components: The surface's definitions as they stand; not modified.
        changes: The entries of the ``changes`` argument, applied in order.

    Returns:
        The touched definitions in the order they were first named, or a refusal that names
        the first entry that does not apply; then none of them did.
    """

    by_id = {str(component.get("id")): component for component in components}
    touched: dict[str, dict[str, Any]] = {}
    diffs: list[str] = []
    for index, change in enumerate(changes):
        given = change if isinstance(change, Mapping) else {}
        component_id = str(given.get("id") or "")
        try:
            if component_id not in by_id:
                raise _ChangeError(
                    f"no component has the id {component_id!r} (there are {', '.join(by_id)}); "
                    "pass a new component whole, in components"
                )
            component = touched.setdefault(component_id, copy.deepcopy(dict(by_id[component_id])))
            before, after = _apply(component, given)
        except (_ChangeError, ExactReplaceError) as exc:
            return refusal("a2ui_change_invalid", detail=f"changes[{index}]: {exc}")
        # The place is a line of both sides, so the diff view shows it over the change.
        place = f"{component_id} {given['path']}\n"
        diffs.append(unified_file_diff(place + before, place + after, f"{component_id}.json"))
    if not touched:
        return refusal("a2ui_change_invalid", detail="changes is empty")
    return Changed(list(touched.values()), "".join(diffs))


def _text(value: Any) -> str:
    return (value if isinstance(value, str) else json.dumps(value, indent=2)) + "\n"


def replaced_components(
    before: Sequence[Mapping[str, Any]], components: list[dict[str, Any]]
) -> Changed:
    """Components given whole, with the difference to the ones they replace."""

    by_id = {str(row.get("id")): row for row in before}
    diffs = (
        unified_file_diff(
            _text(by_id[name]) if (name := str(row.get("id"))) in by_id else "", _text(row), name
        )
        for row in components
    )
    return Changed(components, "".join(diffs))
