"""Whether a tool can take the arguments somebody changed for it.

The agent's own arguments are the tool's to check, and its answer teaches the agent. Arguments a
hook or an approver put in their place are checked before anything runs, because the agent cannot
correct what it did not write. The check is as lenient as the calls themselves are: a value sent
as its JSON text counts, and so does ``null`` for an argument that has a default.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable

from clio_agent.tools.task_call_context import server_arguments
from clio_agent.tools.typed_text_arguments import decode_typed_text_arguments

logger = logging.getLogger(__name__)

#: Typed reason in the log: the tool's own schema cannot be read, so the tool is what checks.
SCHEMA_UNREADABLE = "tool_schema_unreadable"


def native_schema(tool: Any) -> dict[str, Any]:
    """What a tool of CLIO's own or a plugin's takes, as one object schema."""

    properties = {str(name): dict(schema or {}) for name, schema in (tool.args or {}).items()}
    parameters = inspect.signature(tool.func).parameters
    for name, parameter in parameters.items():
        if parameter.default is not inspect.Parameter.empty and name in properties:
            properties[name] = {"anyOf": [properties[name], {"type": "null"}]}
    return {
        "type": "object",
        "properties": properties,
        "required": [
            name
            for name, schema in properties.items()
            if name in parameters
            and parameters[name].default is inspect.Parameter.empty
            and "default" not in schema
        ],
        "additionalProperties": bool(getattr(tool, "has_kwargs", False)),
    }


def problem_with(tool: str, schema: Mapping[str, Any] | None, arguments: Mapping[str, Any]) -> str:
    """Why ``tool`` cannot take ``arguments``; empty when it can.

    Args:
        tool: The tool's name.
        schema: The JSON schema of its arguments; ``None`` when nobody knows it.
        arguments: The whole of the new arguments.
    """

    if not schema:
        return ""
    properties = schema.get("properties")
    given = decode_typed_text_arguments(
        tool, server_arguments(arguments), properties if isinstance(properties, Mapping) else {}
    )
    try:
        wrong = next(Draft202012Validator(schema, registry=Registry()).iter_errors(given), None)
    except (SchemaError, Unresolvable, TypeError, ValueError) as exc:
        logger.warning("%s tool=%s: %s", SCHEMA_UNREADABLE, tool, exc)
        return ""
    if wrong is None:
        return ""
    where = ".".join(str(step) for step in wrong.absolute_path)
    return f"{where}: {wrong.message}" if where else wrong.message


__all__ = ["SCHEMA_UNREADABLE", "native_schema", "problem_with"]
