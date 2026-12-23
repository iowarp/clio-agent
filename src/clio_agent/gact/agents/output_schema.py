"""A caller's JSON Schema for a typed result: checked, validated against, shown to a model.

The schema comes from outside (``output.schema`` on a message), so it is checked before it
is accepted: a valid Draft 2020-12 schema whose references all point into itself. Nothing is
ever fetched. :meth:`OutputSchema.errors` says what is wrong with a value in words a model
can act on; :meth:`OutputSchema.as_argument` is the schema as one argument of a tool, where
its own ``#/$defs/...`` references would no longer resolve.
"""

from __future__ import annotations

import copy
import itertools
import json
from collections.abc import Iterator, Mapping
from datetime import date, datetime, time, timedelta
from functools import cache
from typing import Any
from uuid import UUID

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError
from referencing import Registry

#: How many errors a refused value reports, and how much of each input it quotes.
MAX_ERRORS = 20
MAX_QUOTE = 500
#: How many schema nodes references may expand to before they are kept as references.
MAX_NODES = 4000
#: Keywords holding data, whose content is not a schema.
_DATA = frozenset({"const", "enum", "default", "examples"})
#: Keywords that may stand beside a reference without narrowing it.
_ANNOTATIONS = frozenset({"title", "description", "default", "examples", "deprecated"})


class OutputSchemaInvalid(ValueError):
    """A schema that cannot be used; ``path`` is where, ``reason`` is what is wrong."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"{reason} (at {path})" if path else reason)
        self.path = path
        self.reason = reason


class _Recursive(Exception):
    """The schema's references cannot be written out in place."""


@cache
def _formats() -> FormatChecker:
    """The formats a value is checked for. A caller parses them into its own types, so an
    agent has to hear of a wrong one while it can still correct it."""

    from pydantic import AnyUrl, TypeAdapter  # noqa: PLC0415

    checker = FormatChecker(formats=("email", "ipv4", "ipv6", "regex"))
    types = {
        "date": date,
        "date-time": datetime,
        "duration": timedelta,
        "time": time,
        "uri": AnyUrl,
        "uuid": UUID,
    }
    for name, kind in types.items():
        adapter: TypeAdapter[Any] = TypeAdapter(kind)

        def parses(value: Any, adapter: Any = adapter) -> bool:
            if isinstance(value, str):
                adapter.validate_python(value)
            return True

        checker.checks(name, raises=ValueError)(parses)
    return checker


class OutputSchema:
    """One JSON Schema a caller wants an agent's output to match.

    Raises:
        OutputSchemaInvalid: It is not a JSON Schema, or refers outside itself.
    """

    def __init__(self, schema: Mapping[str, Any]) -> None:
        self.schema = dict(schema)
        try:
            Draft202012Validator.check_schema(
                self.schema, format_checker=FormatChecker(formats=("regex",))
            )
        except SchemaError as exc:
            raise OutputSchemaInvalid(_pointer(exc.absolute_path), exc.message) from exc
        self._check_references(self.schema, "#")
        self._validator = Draft202012Validator(
            self.schema, registry=Registry(), format_checker=_formats()
        )

    def errors(self, value: Any) -> list[dict[str, Any]]:
        """What does not match, as ``{"loc", "msg", "input"}`` rows; empty when it all does."""

        found = (at for error in self._validator.iter_errors(value) for at in _closest(error))
        return [_row(error) for error in itertools.islice(found, MAX_ERRORS)]

    def as_argument(self, name: str) -> dict[str, Any]:
        """The schema as the argument ``name`` of a tool.

        References are written out in place. A recursive schema keeps them, pointing to
        where its definitions then are (``#/properties/<name>/$defs/...``).
        """

        try:
            count = [0]
            return dict(self._written_out(self.schema, (), count, top=True))
        except _Recursive:
            return dict(_moved(copy.deepcopy(self.schema), f"#/properties/{name}"))

    # -- references ------------------------------------------------------------ #

    def _check_references(self, node: Any, at: str) -> None:
        if isinstance(node, list):
            for index, item in enumerate(node):
                self._check_references(item, f"{at}/{index}")
        if not isinstance(node, Mapping):
            return
        for key in ("$dynamicRef", "$id", "$anchor", "$dynamicAnchor"):
            if isinstance(node.get(key), str):
                raise OutputSchemaInvalid(at, f"{key} is not supported; use $ref with #/$defs")
        if isinstance(node.get("$ref"), str):
            self._target(node["$ref"], at)
        for key, value in node.items():
            if key not in _DATA or isinstance(value, Mapping):
                self._check_references(value, f"{at}/{key}")

    def _target(self, ref: str, at: str = "") -> Any:
        """What a reference into this schema points to."""

        if ref != "#" and not ref.startswith("#/"):
            raise OutputSchemaInvalid(at, f"$ref {ref!r} points outside the schema")
        found: Any = self.schema
        for raw in ref[2:].split("/") if ref != "#" else []:
            key = raw.replace("~1", "/").replace("~0", "~")
            if isinstance(found, list) and key.isdigit() and int(key) < len(found):
                found = found[int(key)]
            elif isinstance(found, Mapping) and key in found:
                found = found[key]
            else:
                raise OutputSchemaInvalid(at, f"$ref {ref!r} points to nothing")
        return found

    def _written_out(
        self, node: Any, inside: tuple[str, ...], count: list[int], *, top: bool = False
    ) -> Any:
        count[0] += 1
        if count[0] > MAX_NODES:
            raise _Recursive
        if isinstance(node, list):
            return [self._written_out(item, inside, count) for item in node]
        if not isinstance(node, Mapping):
            return node
        out = {
            key: copy.deepcopy(value)
            if key in _DATA and not isinstance(value, Mapping)
            else self._written_out(value, inside, count)
            for key, value in node.items()
            if key != "$ref"
            and not (top and key in ("$defs", "definitions"))
            # OpenAPI's hint for a union, whose mapping names the definitions left out here.
            and not (key == "discriminator" and "propertyName" in value)
        }
        ref = node.get("$ref")
        if not isinstance(ref, str):
            return out if ref is None else {"$ref": self._written_out(ref, inside, count), **out}
        if ref in inside or ref == "#":
            raise _Recursive
        target = self._written_out(self._target(ref), (*inside, ref), count)
        if isinstance(target, dict) and not (set(out) & set(target)) - _ANNOTATIONS:
            return {**target, **out}
        return {"allOf": [target], **out}


def _moved(node: Any, base: str) -> Any:
    """``node`` with its references pointing below ``base``."""

    if isinstance(node, list):
        return [_moved(item, base) for item in node]
    if not isinstance(node, dict):
        return node
    return {
        key: base + value[1:] if key == "$ref" and isinstance(value, str) else _moved(value, base)
        for key, value in node.items()
    }


def _closest(error: ValidationError) -> Iterator[ValidationError]:
    """``error``, or for a union the problems of the alternative the value comes closest to:
    one whose tag and type it has, then the one with the fewest problems."""

    if error.validator not in ("anyOf", "oneOf") or not error.context:
        yield error
        return
    alternatives: dict[Any, list[ValidationError]] = {}
    for problem in error.context:
        alternatives.setdefault(problem.relative_schema_path[0], []).append(problem)

    def distance(problems: list[ValidationError]) -> tuple[bool, bool, int]:
        other_tag = any(problem.validator == "const" for problem in problems)
        other_type = any(p.validator == "type" and not p.relative_path for p in problems)
        return other_type, other_tag, len(problems)

    for problem in min(alternatives.values(), key=distance):
        yield from _closest(problem)


def _row(error: ValidationError) -> dict[str, Any]:
    text = json.dumps(error.instance, default=str)
    quoted = error.instance if len(text) <= MAX_QUOTE else text[:MAX_QUOTE] + "..."
    message = error.message
    if len(message) > MAX_QUOTE:
        message = f"{message[:MAX_QUOTE]}... ({error.validator})"
    return {"loc": list(error.absolute_path), "msg": message, "input": quoted}


def _pointer(path: Any) -> str:
    return "/".join(["#", *(str(part) for part in path)])


__all__ = ["OutputSchema", "OutputSchemaInvalid"]
