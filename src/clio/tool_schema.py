"""What a script's tool takes: a function's signature as a JSON schema, and back.

:func:`input_schema` is what the agent is told, and :func:`arguments` turns the arguments
of one call into what the function expects: a ``BaseModel`` parameter gets the model, a
``Path`` a path, a parameter left out its default. A parameter that takes the ``PluginHost`` is
CLIO's to give, so the agent never hears of it. Both read the signature the way
pydantic does, so ``Annotated[int, Field(ge=1, description="...")]`` works too.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Mapping
from typing import Any

from clio.host import host_parameter


class SignatureError(TypeError):
    """A function an agent cannot be offered as a tool."""


def input_schema(function: Callable[..., Any]) -> dict[str, Any]:
    """The JSON schema of ``function``'s arguments, as one object without ``$ref``.

    Raises:
        SignatureError: A parameter cannot be described to a model.
    """

    from pydantic import TypeAdapter  # noqa: PLC0415 - loaded with the first tool

    for parameter in inspect.signature(function).parameters.values():
        if parameter.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
            inspect.Parameter.POSITIONAL_ONLY,
        ):
            raise SignatureError(
                f"its parameter {str(parameter)!r} has no name the agent can use; give every "
                "parameter a name of its own"
            )
    try:
        host_parameter(function)
    except ValueError as exc:  # two parameters that take it
        raise SignatureError(str(exc)) from exc
    try:
        taken: Any = _capture(function)  # pydantic reads a function as its arguments
        schema = TypeAdapter(taken).json_schema()
    except NameError as exc:
        raise SignatureError(
            f"the type of a parameter is not known where the function is defined: {exc}"
        ) from exc
    except Exception as exc:  # noqa: BLE001 - pydantic has many errors for one mistake
        text = str(exc).splitlines()[0]
        raise SignatureError(f"a parameter's type cannot be described as JSON: {text}") from exc
    definitions = schema.pop("$defs", {})
    found: dict[str, Any] = _inlined(schema, definitions, ())
    found.setdefault("properties", {})
    return {key: value for key, value in found.items() if key != "additionalProperties"}


def arguments(function: Callable[..., Any], given: Mapping[str, Any]) -> dict[str, Any]:
    """``given`` as ``function`` expects it.

    Raises:
        pydantic.ValidationError: An argument is missing, unknown or of the wrong kind.
    """

    from pydantic import validate_call  # noqa: PLC0415

    found: dict[str, Any] = validate_call(_capture(function))(**given)
    return found


def _capture(function: Callable[..., Any]) -> Callable[..., Any]:
    """A function with ``function``'s parameters that returns them."""

    signature = inspect.signature(function)
    host = host_parameter(function)
    names = [name for name in signature.parameters if name != host]

    @functools.wraps(function)
    def capture(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return dict(zip(names, args, strict=False)) | kwargs

    if host:
        del capture.__wrapped__  # its signature has the host
        capture.__annotations__ = {
            name: kind for name, kind in capture.__annotations__.items() if name != host
        }
        kept = [signature.parameters[name] for name in names]
        capture.__signature__ = signature.replace(parameters=kept)  # type: ignore[attr-defined]
    return capture


def _inlined(node: Any, definitions: Mapping[str, Any], inside: tuple[str, ...]) -> Any:
    if isinstance(node, list):
        return [_inlined(item, definitions, inside) for item in node]
    if not isinstance(node, dict):
        return node
    reference = node.get("$ref")
    if not isinstance(reference, str):
        return {key: _inlined(value, definitions, inside) for key, value in node.items()}
    name = reference.rsplit("/", 1)[-1]
    if name in inside:
        raise SignatureError(f"the type {name} contains itself, which a tool cannot take")
    target = _inlined(definitions[name], definitions, (*inside, name))
    beside = {key: value for key, value in node.items() if key != "$ref"}
    return {**target, **_inlined(beside, definitions, inside)}


__all__ = ["SignatureError", "arguments", "input_schema"]
