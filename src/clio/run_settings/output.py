"""``output_schema`` and ``output_retries``: a result in the script's own type.

The type goes to the server as a JSON Schema with each message, and the agent submits a value
that matches it, corrected up to ``output_retries`` times. The value comes back as data on
the final message and is validated into the type here: ``result.output``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic.errors import PydanticUserError
from pydantic_core import SchemaError

from clio.run_settings import Run
from clio.settings import SettingValue
from clio_agent.client.names import Status

if TYPE_CHECKING:
    from clio_agent.client.results import RunResult

SETTINGS = {
    "output_schema": "the type of result.output",
    "output_retries": "how often the agent may correct an output that does not match",
}
#: ``output_retries`` when nobody gives it.
DEFAULT_RETRIES = 3


def check(name: str, value: Any) -> Any:
    if name == "output_retries":
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"output_retries takes a whole number; got {value!r}")
        if value < 0:
            raise ValueError(f"output_retries must be 0 or more; got {value}")
        return value
    takes = (
        "output_schema takes a type that can be written as JSON: a Pydantic model, a dataclass, "
        'a TypedDict, an Enum, or a type such as list[Row] or Literal["a", "b"]; '
        f"got {value!r}"
    )
    if isinstance(value, str | Mapping | BaseModel):
        raise TypeError(f"{takes}, which is a value")
    try:
        TypeAdapter(value).json_schema()
    except (PydanticUserError, SchemaError, TypeError) as exc:
        raise TypeError(f"{takes} ({str(exc).splitlines()[0]})") from exc
    return value


def message_fields(given: dict[str, Any]) -> dict[str, Any]:
    kind = given.get("output_schema")
    if kind is None:
        return {}
    return {"output": {"schema": TypeAdapter(kind).json_schema(), "retries": _retries(given)}}


def after_result(run: Run, result: RunResult, given: dict[str, Any]) -> None:
    from clio_agent.client.types import ErrorInfo  # noqa: PLC0415

    kind = given.get("output_schema")
    if kind is None:
        return
    if given.get("output_retries") is None:
        result.settings["output_retries"] = SettingValue(DEFAULT_RETRIES, "default")
    if result.status != "completed":
        return
    submitted = result._submitted or {}
    if "value" not in submitted:
        error = ErrorInfo(
            error="output_missing",
            message=(
                "The run completed, but the server returned no typed output for it. "
                "The agent's answer is in result.text."
            ),
            details={"message_id": result.message_id},
        )
    else:
        try:
            result._output = TypeAdapter(kind).validate_json(json.dumps(submitted["value"]))
            return
        except ValidationError as exc:
            errors = exc.errors(include_url=False, include_context=False)
            first = f"{'.'.join(map(str, errors[0]['loc'])) or 'output'}: {errors[0]['msg']}"
            error = ErrorInfo(
                error="output_invalid",
                message=(
                    f"The agent's output matches the JSON Schema of {show('', kind)}, but "
                    f"{show('', kind)} itself refuses it: {first}. A rule that only Python "
                    "code checks (a validator) is not part of the schema the agent sees."
                ),
                details={"value": submitted["value"], "errors": errors},
            )
    result.status, result.error = Status.failed, error


def show(name: str, value: Any) -> Any:
    if name == "output_retries":
        return value
    return value.__name__ if isinstance(value, type) else str(value)


def _retries(given: dict[str, Any]) -> int:
    retries = given.get("output_retries")
    return DEFAULT_RETRIES if retries is None else int(retries)


__all__ = ["DEFAULT_RETRIES", "SETTINGS"]
