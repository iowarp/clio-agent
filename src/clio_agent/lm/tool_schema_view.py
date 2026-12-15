"""The schema a provider is shown for a tool whose input schema has a top-level combinator.

An MCP server may publish ``{"oneOf": [{...}, {...}]}`` (or ``anyOf`` / ``allOf``) as a
tool's whole input schema. Some model APIs refuse such a tool: they want one ``type:
object`` schema. This module builds that one schema (the *provider view*) for a provider
that declares ``top_level_combinator = "refused"``; every seam that shows a tool schema to
a model goes through :func:`tool_parameters`, so the model never sees two shapes.

The view is only what the model reads. The bound tool keeps the server's own schema, the
model's arguments reach the server unchanged, and the server validates them against its
own schema and answers with its own error. Nothing here rewrites an argument.
"""

from __future__ import annotations

import contextvars
import copy
import json
from collections.abc import Mapping
from typing import Any

#: The provider whose model the running turn is built for (set by the react loop). Seams
#: that show a schema outside the loop's own call (``search_tools``, the text protocol's
#: schema reader) read it; unset means an unknown provider, which gets the merged view.
PROVIDER_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "clio_tool_schema_provider", default=""
)

_COMBINATORS = ("oneOf", "anyOf", "allOf")
_TRACED: set[tuple[str, str, str]] = set()
_TRACED_LIMIT = 4096


def has_top_level_combinator(schema: Any) -> bool:
    """Whether ``schema``'s top level carries a ``oneOf`` / ``anyOf`` / ``allOf`` list."""
    return isinstance(schema, Mapping) and any(
        isinstance(schema.get(key), list) and schema[key] for key in _COMBINATORS
    )


def merge_top_level_combinator(schema: Any) -> Any:
    """One ``type: object`` schema for a top-level combinator; the input itself otherwise.

    Returns ``schema`` unchanged (same object) when its top level is already a plain
    object, or when a branch cannot be read as an object schema (a non-object branch, a
    ``$ref`` that does not resolve inside the schema).

    The merge: the branches' properties become one ``properties`` map; a property that is
    a constant (``const`` or a one-value ``enum``) in several branches becomes an ``enum``
    of those constants; differing schemas become an ``anyOf``; ``required`` is what every
    ``oneOf``/``anyOf`` branch requires (an ``allOf`` adds its requirements); the
    top-level ``properties``, ``required``, ``description`` and ``$defs`` are kept.
    Combinators inside properties are left alone. The description gains one line per
    branch so the model can still form a valid call.
    """
    if not has_top_level_combinator(schema):
        return schema
    defs = {**dict(schema.get("definitions") or {}), **dict(schema.get("$defs") or {})}
    intersect = _branches(schema.get("allOf"), defs)
    alternatives = _branches(schema.get("oneOf"), defs)
    anyof = _branches(schema.get("anyOf"), defs)
    if intersect is None or alternatives is None or anyof is None:
        return schema
    branches = [*alternatives, *anyof]

    base_props: dict[str, list[Any]] = {}
    required: list[str] = []
    for part in [schema, *intersect]:
        for name, prop in (part.get("properties") or {}).items():
            base_props.setdefault(name, []).append(prop)
        required += [r for r in part.get("required") or [] if r not in required]

    variants: dict[str, list[Any]] = {name: list(items) for name, items in base_props.items()}
    for branch in branches:
        for name, prop in (branch.get("properties") or {}).items():
            variants.setdefault(name, []).append(prop)
    if branches:
        shared = set.intersection(*(set(b.get("required") or []) for b in branches))
        required += [r for b in branches[:1] for r in b.get("required") or [] if r in shared]
        required = list(dict.fromkeys(required))

    merged: dict[str, Any] = {
        key: value for key, value in schema.items() if key not in {*_COMBINATORS, "required"}
    }
    merged["type"] = "object"
    merged["properties"] = {
        name: _merge_property(items, conjunction=name in base_props and not branches)
        for name, items in variants.items()
    }
    if required:
        merged["required"] = required
    if "additionalProperties" not in merged and branches:
        if all(b.get("additionalProperties") is False for b in branches):
            merged["additionalProperties"] = False
    note = _branch_note(branches)
    if note:
        merged["description"] = "\n".join(
            part for part in (str(schema.get("description") or "").rstrip(), note) if part
        )
    return merged


def tool_parameters(tool: Any, *, provider_id: str | None = None) -> dict[str, Any]:
    """The parameters schema shown to the model for a ``dspy.Tool``, in its provider view."""
    spec = tool.format_as_litellm_function_call()["function"]
    return provider_view(
        spec["parameters"], tool_name=str(spec.get("name") or ""), provider_id=provider_id
    )


def provider_view(schema: Any, *, tool_name: str, provider_id: str | None = None) -> Any:
    """``schema`` as the provider's model is shown it (the one function every seam calls).

    A plain-object schema comes back unchanged (same object). A top-level combinator is
    merged unless the provider declared ``top_level_combinator = "accepted"``; an unknown
    provider gets the merge. The choice is traced once per tool per session.
    """
    if not has_top_level_combinator(schema):
        return schema
    pid = provider_id if provider_id is not None else PROVIDER_ID.get()
    mode = _declared(pid)
    if mode == "accepted":
        _trace(pid, tool_name, "kept", "the provider accepts a top-level combinator")
        return schema
    merged = merge_top_level_combinator(schema)
    if merged is schema:
        _trace(pid, tool_name, "kept", "a branch could not be merged into one object")
    else:
        why = "provider refuses a top-level combinator" if mode else "provider unknown"
        _trace(pid, tool_name, "merged", why)
    return merged


def _declared(provider_id: str) -> str:
    """The provider's declared ``top_level_combinator`` ("" when it declares none)."""
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415

    provider = get_provider(provider_id) if provider_id else None
    return provider.top_level_combinator if provider is not None else ""


def _trace(provider_id: str, tool_name: str, choice: str, why: str) -> None:
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.runtime import trace  # noqa: PLC0415

    key = (_ctx.active_session_id(), provider_id, tool_name)
    if key in _TRACED:
        return
    if len(_TRACED) >= _TRACED_LIMIT:
        _TRACED.clear()
    _TRACED.add(key)
    trace.event(
        "TOOLS",
        "tool_schema_view tool=%s provider=%s view=%s why=%s",
        tool_name,
        provider_id or "unknown",
        choice,
        why,
    )


def _branches(items: Any, defs: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """The object-schema branches of a combinator list (``[]`` if absent, ``None`` if unreadable)."""
    if items is None:
        return []
    if not isinstance(items, list):
        return None
    out: list[dict[str, Any]] = []
    for item in items:
        resolved = _resolve(item, defs)
        if resolved is None or resolved.get("type", "object") != "object":
            return None
        if has_top_level_combinator(resolved):
            return None
        out.append(resolved)
    return out


def _resolve(item: Any, defs: Mapping[str, Any]) -> dict[str, Any] | None:
    """A branch with its local ``$ref`` (``#/$defs/X``, ``#/definitions/X``) resolved."""
    seen: set[str] = set()
    while isinstance(item, Mapping) and isinstance(item.get("$ref"), str):
        ref = item["$ref"]
        prefix = next((p for p in ("#/$defs/", "#/definitions/") if ref.startswith(p)), None)
        name = ref[len(prefix) :] if prefix else ""
        if not prefix or name not in defs or ref in seen:
            return None
        seen.add(ref)
        siblings = {k: v for k, v in item.items() if k != "$ref"}
        item = (
            {**copy.deepcopy(dict(defs[name])), **siblings}
            if isinstance(defs[name], Mapping)
            else None
        )
    return dict(item) if isinstance(item, Mapping) else None


def _constant(schema: Any) -> tuple[bool, Any]:
    """``(True, value)`` for a ``const`` or one-value ``enum`` schema."""
    if not isinstance(schema, Mapping):
        return False, None
    if "const" in schema:
        return True, schema["const"]
    values = schema.get("enum")
    if isinstance(values, list) and len(values) == 1:
        return True, values[0]
    return False, None


def _merge_property(items: list[Any], *, conjunction: bool) -> Any:
    """One property schema from the schemas the branches give it."""
    # An empty schema (a placeholder a server declares beside the combinator) accepts
    # anything, so beside a real schema it says nothing.
    informative = [item for item in items if item != {}]
    unique: list[Any] = []
    for item in informative or items:
        if item not in unique:
            unique.append(item)
    if len(unique) == 1:
        return unique[0]
    if conjunction:  # an allOf part restates a property: both must hold
        return {"allOf": unique}
    constants = [_constant(item) for item in unique]
    if all(is_const for is_const, _ in constants):
        values: list[Any] = []
        for _, value in constants:
            if value not in values:
                values.append(value)
        merged: dict[str, Any] = {"enum": values}
        kinds = {item["type"] for item in unique if isinstance(item, Mapping) and "type" in item}
        if len(kinds) == 1:
            merged = {"type": kinds.pop(), **merged}
        return merged
    return {"anyOf": unique}


def _branch_note(branches: list[dict[str, Any]]) -> str:
    """The sentence and one line per branch telling the model which fields go together."""
    if len(branches) < 2:
        return ""
    names = list(dict.fromkeys(n for b in branches for n in (b.get("properties") or {})))
    discriminator = next(
        (
            n
            for n in names
            if all(_constant((b.get("properties") or {}).get(n))[0] for b in branches)
        ),
        None,
    )
    lines: list[str] = []
    for index, branch in enumerate(branches, start=1):
        needs = [r for r in branch.get("required") or [] if r != discriminator]
        asks = "requires " + ", ".join(needs) if needs else "requires nothing more"
        if discriminator:
            value = json.dumps(_constant(branch["properties"][discriminator])[1])
            lines.append(f"- {discriminator}={value}: {asks}")
        else:
            lines.append(f"- variant {index}: {asks}")
    head = (
        f"The fields allowed together depend on `{discriminator}`:"
        if discriminator
        else "The fields allowed together depend on the variant:"
    )
    return "\n".join([head, *lines])
