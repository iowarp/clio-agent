"""A tool whose function is somewhere else: its arguments come from a JSON schema.

A script's tools and those of a plugin with a process of its own are called here with keyword
arguments and run elsewhere. The agent's tools are read from a function's signature, so the
schema is put on the function that passes the call on.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from typing import Any


def declared(
    call: Callable[..., Any], name: str, description: str, schema: Mapping[str, Any]
) -> None:
    """Give ``call`` the name, the text and the parameters of the tool it passes on."""

    properties = dict(schema.get("properties") or {})
    required = set(schema.get("required") or ())
    call.__name__ = name
    call.__doc__ = description
    call.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [
            inspect.Parameter(
                key,
                inspect.Parameter.KEYWORD_ONLY,
                default=inspect.Parameter.empty if key in required else spec.get("default"),
            )
            for key, spec in properties.items()
        ]
    )


def given(arguments: Mapping[str, Any], schema: Mapping[str, Any]) -> dict[str, Any]:
    """``arguments`` without the optional ones nobody gave, whose default the schema does not
    state: the function has it."""

    required = set(schema.get("required") or ())
    unstated = {
        key
        for key, spec in (schema.get("properties") or {}).items()
        if key not in required and "default" not in spec
    }
    return {
        key: value for key, value in arguments.items() if value is not None or key not in unstated
    }


__all__ = ["declared", "given"]
