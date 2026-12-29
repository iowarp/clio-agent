"""What CLIO wrote on an ACP connection, held against the protocol's own models.

The SDK reads leniently what it receives: a field it cannot read counts as left out. So
the ends of these tests keep every message as it was on the wire, and :func:`problems`
reads CLIO's strictly, with the models of the schema the SDK is generated from.
"""

from __future__ import annotations

from typing import Any

from acp import schema
from pydantic import TypeAdapter, ValidationError

#: Each method: what is asked, and what it is answered with (``None`` for a notification).
METHODS: dict[str, tuple[Any, Any]] = {
    "initialize": (schema.InitializeRequest, schema.InitializeResponse),
    "authenticate": (schema.AuthenticateRequest, schema.AuthenticateResponse),
    "session/new": (schema.NewSessionRequest, schema.NewSessionResponse),
    "session/load": (schema.LoadSessionRequest, schema.LoadSessionResponse),
    "session/prompt": (schema.PromptRequest, schema.PromptResponse),
    "session/set_mode": (schema.SetSessionModeRequest, schema.SetSessionModeResponse),
    "session/set_config_option": (
        schema.SetSessionConfigOptionBooleanRequest | schema.SetSessionConfigOptionSelectRequest,
        schema.SetSessionConfigOptionResponse,
    ),
    "session/request_permission": (
        schema.RequestPermissionRequest,
        schema.RequestPermissionResponse,
    ),
    "elicitation/create": (schema.CreateElicitationRequest, schema.CreateElicitationResponse),
    "session/cancel": (schema.CancelNotification, None),
    "session/update": (schema.SessionNotification, None),
    "$/cancel_request": (schema.CancelRequestNotification, None),
}


def _read(model: Any, value: Any) -> str:
    """Why ``value`` is not a ``model``, or says something ``model`` has no field for."""

    try:
        adapter = TypeAdapter(model)
        read = adapter.validate_python(value)
    except ValidationError as exc:
        return str(exc)
    known = adapter.dump_python(read, mode="json", by_alias=True, exclude_unset=True)
    return "" if known == value else f"{value} was read as {known}"


def problems(received: list[dict[str, Any]], sent: list[dict[str, Any]]) -> list[str]:
    """What is wrong with the messages ``received`` from CLIO.

    Args:
        received: The messages CLIO wrote.
        sent: The messages of the other end, whose requests CLIO's answers belong to.
    """

    asked = {row["id"]: row["method"] for row in sent if "method" in row and "id" in row}
    out: list[str] = []
    for row in received:
        method, model, value = row.get("method"), None, None
        if method is not None:
            model, value = METHODS.get(method, (None, None))[0], row.get("params")
            wrong = "a method the protocol does not have" if model is None else ""
            if model is not None and ("id" in row) == (METHODS[method][1] is None):
                wrong = "a request sent as a notification, or the other way round"
        elif "error" in row:
            method, model, value = asked.get(row["id"]), schema.Error, row["error"]
            wrong = ""
        else:
            method = asked.get(row["id"])
            wrong = "" if method in METHODS else "an answer to nothing that was asked"
            model, value = METHODS[method][1] if method in METHODS else None, row.get("result")
        if row.get("jsonrpc") != "2.0":
            wrong = "not JSON-RPC 2.0"
        if wrong := wrong or _read(model, value):
            out.append(f"{method}: {wrong}")
    return out
