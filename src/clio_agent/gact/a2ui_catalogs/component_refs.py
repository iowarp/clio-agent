"""Which component properties hold references to other components, read from a catalog.

A2UI attaches a component to a surface only through properties typed as the
protocol's ``ComponentId`` or ``ChildList`` (``common_types.json#/$defs/...``).
Reading those references out of the catalog the surface validates against
lets the producer's root-tree check follow every slot a catalog declares,
for every component type, with no per-component code: a new component with
its own reference slots is covered as soon as its catalog declares them.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from clio_agent.gact.a2ui_catalogs.registry import CatalogEntry

#: A path segment meaning "each element of this array".
ITEMS = "[]"

#: A reference slot: the property path from a component to a component id.
SlotPath = tuple[str, ...]
#: ``{component name: its reference slots}``.
ReferenceSlots = Mapping[str, tuple[SlotPath, ...]]

_COMPONENT_ID_SUFFIX = "common_types.json#/$defs/ComponentId"
_CHILD_LIST_SUFFIX = "common_types.json#/$defs/ChildList"
_LOCAL_DEF_PREFIX = "#/$defs/"
_COMBINATORS = ("allOf", "anyOf", "oneOf")

_CACHE: dict[str, dict[str, tuple[SlotPath, ...]]] = {}
_CACHE_LOCK = threading.Lock()


def _walk(
    node: Any,
    path: SlotPath,
    defs: Mapping[str, Any],
    resolving: frozenset[str],
    out: list[SlotPath],
) -> None:
    if not isinstance(node, Mapping):
        return
    ref = node.get("$ref")
    if isinstance(ref, str):
        if ref.endswith(_COMPONENT_ID_SUFFIX):
            out.append(path)
        elif ref.endswith(_CHILD_LIST_SUFFIX):
            # The protocol's two ChildList shapes: a static id list, or a
            # template whose ``componentId`` is rendered once per data item.
            out.append((*path, ITEMS))
            out.append((*path, "componentId"))
        elif ref.startswith(_LOCAL_DEF_PREFIX) and ref not in resolving:
            _walk(defs.get(ref[len(_LOCAL_DEF_PREFIX) :]), path, defs, resolving | {ref}, out)
    for keyword in _COMBINATORS:
        branches = node.get(keyword)
        if isinstance(branches, Sequence) and not isinstance(branches, str):
            for branch in branches:
                _walk(branch, path, defs, resolving, out)
    properties = node.get("properties")
    if isinstance(properties, Mapping):
        for key, schema in properties.items():
            _walk(schema, (*path, str(key)), defs, resolving, out)
    _walk(node.get("items"), (*path, ITEMS), defs, resolving, out)


def _file_slots(file: Mapping[str, Any]) -> dict[str, tuple[SlotPath, ...]]:
    defs = file.get("$defs")
    defs = defs if isinstance(defs, Mapping) else {}
    components = file.get("components")
    slots: dict[str, tuple[SlotPath, ...]] = {}
    if not isinstance(components, Mapping):
        return slots
    for name, schema in components.items():
        found: list[SlotPath] = []
        _walk(schema, (), defs, frozenset(), found)
        # A component's own ``id`` is its definition, never a reference.
        unique = tuple(dict.fromkeys(path for path in found if path and path != ("id",)))
        if unique:
            slots[str(name)] = unique
    return slots


def _cached_slots(entry: "CatalogEntry") -> dict[str, tuple[SlotPath, ...]]:
    with _CACHE_LOCK:
        cached = _CACHE.get(entry.checksum)
    if cached is not None:
        return cached
    computed = _file_slots(entry.file)
    with _CACHE_LOCK:
        return _CACHE.setdefault(entry.checksum, computed)


def catalog_reference_slots(entry: "CatalogEntry") -> dict[str, tuple[SlotPath, ...]]:
    """Return every component's reference slots declared by ``entry``'s catalog.

    A catalog component that re-declares a component of the protocol's Basic
    catalog (same name) also keeps Basic's reference slots, so a re-declaration
    that types a slot as a plain string still attaches what Basic attaches.
    """

    from clio_agent.gact.a2ui_catalogs.builtin import load_builtin_catalogs  # noqa: PLC0415

    own = _cached_slots(entry)
    basic_entry = load_builtin_catalogs()[0]
    if basic_entry.checksum == entry.checksum:
        return dict(own)
    basic = _cached_slots(basic_entry)
    components = entry.file.get("components")
    names = components.keys() if isinstance(components, Mapping) else ()
    merged: dict[str, tuple[SlotPath, ...]] = {}
    for name in names:
        paths = (*own.get(str(name), ()), *basic.get(str(name), ()))
        if paths:
            merged[str(name)] = tuple(dict.fromkeys(paths))
    return merged


def referenced_ids(component: Mapping[str, Any], slots: Sequence[SlotPath]) -> list[str]:
    """Return the component ids ``component`` references through ``slots``."""

    found: list[str] = []
    for path in slots:
        values: list[Any] = [component]
        for segment in path:
            step: list[Any] = []
            for value in values:
                if segment == ITEMS:
                    if isinstance(value, list):
                        step.extend(value)
                elif isinstance(value, Mapping) and segment in value:
                    step.append(value[segment])
            values = step
        found.extend(value for value in values if isinstance(value, str))
    return found


def format_slot(path: SlotPath) -> str:
    """Render a slot path the way a producer writes it, e.g. ``tabs[].child``."""

    text = ""
    for segment in path:
        if segment == ITEMS:
            text += ITEMS
        else:
            text += f".{segment}" if text else segment
    return text


__all__ = [
    "ITEMS",
    "ReferenceSlots",
    "SlotPath",
    "catalog_reference_slots",
    "format_slot",
    "referenced_ids",
]
