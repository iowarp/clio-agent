"""The typed result a message asks for: the ``output`` field of ``submit``.

``POST /v1/sessions/{sid}/messages`` takes ``output: {"schema": <JSON Schema>, "retries":
<int>}``. For the turn that answers the message, the schema becomes one more output field of
the agent, ``output``, which rides the ``submit`` tool like ``workflow_state`` does. The
value the agent submits comes back on the final assistant message, as
``metadata["output"] = {"value": ..., "corrections": <int>}``; it is never read out of prose.

An output that does not match is the agent's to correct, at most ``retries`` times:

* a ``submit`` whose ``output`` does not match gets the errors as that call's result, and the
  agent goes on in its loop (:class:`TypedSubmitTool`);
* an agent that ends its turn without a valid output is sent back with one message
  (:func:`send_back`), as a Stop hook sends one back: the turn's ``message.completed`` says
  ``stop_hook_redrive`` and a client follows the next turn.

Both count against the one limit. After it the turn fails with ``output_schema_unmet``,
whose details carry the count and the last errors; the agent's prose stays on the message.
Nothing else is decided here: no model call fills the field in, and prose is not parsed.

The request is stored on the user message (:data:`REQUEST_KEY`). A turn that continues that
message's work takes it over (:func:`_request_for`): the correction itself, a Stop hook's
extra turn, a steering message the turn ended without reading, a restart's recovery.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from clio_agent.gact.agents.dspy_native_tool import ClioNativeTool, ToolArgumentError
from clio_agent.gact.agents.output_schema import OutputSchema, OutputSchemaInvalid
from clio_agent.tools.typed_text_arguments import decode_typed_text_arguments

if TYPE_CHECKING:
    from clio_agent.gact.hooks.stop_loop import StopLoopResult
    from clio_agent.gact.message_contract import PostMessageRequest
    from clio_agent.gact.turn_state import TurnState

logger = logging.getLogger(__name__)

#: The agent's output field, and the assistant message's metadata key holding its value.
FIELD = "output"
#: The user message's metadata key holding the request (``{"schema", "retries"}``).
REQUEST_KEY = "output_request"
#: Marks the input that sends an agent back for its output.
CORRECTION_KEY = "output_correction"
#: The turn's typed error once the retries are used up.
UNMET = "output_schema_unmet"
#: The injections: what the agent is told at the turn's start, and when it is sent back.
NOTE_SOURCE = "typed_output"
CORRECTION_SOURCE = "typed_output_correction"
#: Marks a message sent to add to the running turn (``delivery="steer"``). The recorded
#: ``delivery`` also says "steer" of a new request that arrived as the last turn closed.
STEER_KEY = "steer_requested"
#: Inputs that continue the latest request's work rather than start their own.
_CONTINUES = (CORRECTION_KEY, STEER_KEY, "stop_loop_redrive", "stop_defer_redrive", "resumes_turn")
#: Turns that wait for a person's choice: they ended without an answer on purpose.
_WAITING = frozenset({"draft_alternatives_yield", "variant_pick_yield"})
_MISSING: Any = object()


class TypedOutput:
    """One turn's requested output: its schema, and how many corrections it has cost."""

    def __init__(
        self, schema: Mapping[str, Any], retries: int, *, corrections: int = 0, session_id: str = ""
    ) -> None:
        self.schema = OutputSchema(schema)
        self.retries = retries
        self.corrections = corrections
        self.session_id = session_id
        self.errors: list[dict[str, Any]] = []
        #: The retries are used up and the last output did not match.
        self.unmet = False
        #: The turn ended without a valid output and the agent is to be sent back.
        self.sends_back = False
        self._lock = threading.Lock()

    def refuse(self, errors: list[dict[str, Any]]) -> None:
        """Count one output that did not match."""

        with self._lock:
            self.errors = errors
            if self.corrections >= self.retries:
                self.unmet = True
            else:
                self.corrections += 1

    def argument(self) -> dict[str, Any]:
        """The schema as ``submit`` shows it."""

        shown = self.schema.as_argument(FIELD)
        shown.setdefault("description", "The typed result of this request, matching this schema.")
        return shown

    def told(self) -> str:
        """The last errors, one line each."""

        return "\n".join(f"- {_line(error)}" for error in self.errors)


#: The running turn's request. Set for every turn, so none inherits another's.
_ACTIVE: ContextVar[TypedOutput | None] = ContextVar("clio_typed_output", default=None)


class _OutputField:
    """The annotation of a requested ``output`` field; a subclass names its request."""

    request: TypedOutput

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: Any) -> Any:
        from pydantic_core import core_schema  # noqa: PLC0415

        return core_schema.any_schema()  # TypedSubmitTool validates, and counts


# --------------------------------------------------------------------------- #
# the request
# --------------------------------------------------------------------------- #


def request_metadata(request: PostMessageRequest) -> dict[str, Any]:
    """What the accepted user message keeps for its turn: its ``output`` request, or that it
    steers a turn which may have one.

    Raises:
        HTTPException: 422 ``invalid_output_schema``, saying what is wrong with the schema.
    """

    output = request.output
    if output is None:
        return {STEER_KEY: True} if request.delivery == "steer" else {}
    try:
        OutputSchema(output.json_schema)
    except OutputSchemaInvalid as exc:
        from fastapi import HTTPException  # noqa: PLC0415

        from clio_agent.gact.types import ErrorEnvelope, ErrorInfo  # noqa: PLC0415

        raise HTTPException(
            status_code=422,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="invalid_output_schema",
                    message=f"output.schema cannot be used: {exc}",
                    details={"path": exc.path, "reason": exc.reason},
                    recoverable=True,
                )
            ).model_dump(exclude_none=True),
        ) from exc
    return {REQUEST_KEY: {"schema": output.json_schema, "retries": output.retries}}


def repeated_request(message: Any) -> dict[str, Any]:
    """The metadata a retry of ``message`` carries, so it answers in the same type."""

    metadata = getattr(message, "metadata", None) or {}
    return {REQUEST_KEY: metadata[REQUEST_KEY]} if metadata.get(REQUEST_KEY) else {}


def _request_for(app: Any, session_id: str, metadata: Mapping[str, Any]) -> TypedOutput | None:
    """The request a turn answers: its message's own, or the one whose work it continues."""

    if own := metadata.get(REQUEST_KEY):
        return TypedOutput(own["schema"], int(own["retries"]), session_id=session_id)
    if not any(metadata.get(key) for key in _CONTINUES):
        return None
    corrections: int | None = None
    for message in reversed(list(app.state.messages.get(session_id, []) or ())):
        found = message.metadata if isinstance(message.metadata, dict) else {}
        if message.role == "assistant" and corrections is None and FIELD in found:
            corrections = int(found[FIELD].get("corrections") or 0)
        if message.role != "user":
            continue
        if request := found.get(REQUEST_KEY):
            return TypedOutput(
                request["schema"],
                int(request["retries"]),
                corrections=corrections or 0,
                session_id=session_id,
            )
        if not found.get(STEER_KEY):
            return None
    return None


def open_turn(app: Any, session_id: str, metadata: Mapping[str, Any]) -> TypedOutput | None:
    """The turn's request, bound for the agent build and the loop that follow."""

    request = _request_for(app, session_id, metadata)
    _ACTIVE.set(request)
    return request


# --------------------------------------------------------------------------- #
# the agent's side
# --------------------------------------------------------------------------- #


def turn_note(state: TurnState) -> str | None:
    """What a turn with a request tells the agent, once at its start."""

    if state.typed_output is None:
        return None
    from clio_agent import injections  # noqa: PLC0415

    return injections.render(NOTE_SOURCE, {}, app=state.app, session_id=state.sid)


def _active_request() -> TypedOutput | None:
    """The request of the turn running in this context, if it asked for a typed result."""

    from clio_agent.gact import context as _ctx  # noqa: PLC0415

    request = _ACTIVE.get()
    if request is None or request.session_id != _ctx.active_session_id():
        return None
    return request


def requested_now() -> bool:
    """Whether the turn running in this context asked for a typed result."""

    return _active_request() is not None


def with_output_field(outputs: list[tuple[str, str, Any]]) -> list[tuple[str, str, Any]]:
    """An agent's output fields, with ``output`` when the running turn requests one."""

    request = _active_request()
    if request is None:
        return outputs
    annotation = type("RequestedOutput", (_OutputField,), {"request": request})
    kept = [row for row in outputs if row[0] != FIELD]
    return [*kept, (FIELD, "The typed result of this request.", annotation)]


def requested(signature: Any) -> TypedOutput | None:
    """The request ``signature`` was built for, if any."""

    field = signature.output_fields.get(FIELD)
    return requested_by(getattr(field, "annotation", None))


def requested_by(annotation: Any) -> TypedOutput | None:
    """The request behind an output field's ``annotation``, if it is a requested output."""

    if isinstance(annotation, type) and issubclass(annotation, _OutputField):
        return annotation.request
    return None


class TypedSubmitTool(ClioNativeTool):
    """``submit`` with a requested ``output``, which is checked here and counted."""

    def _validate_and_parse_args(self, **kwargs: Any) -> Any:
        request = requested_by((self.arg_types or {}).get(FIELD))
        assert request is not None
        schemas = dict(self.args or {})
        given = decode_typed_text_arguments(str(self.name), kwargs, {FIELD: schemas.get(FIELD)})
        value = given.pop(FIELD, _MISSING)
        errors = (
            [_error("submit was called without it")]
            if value is _MISSING
            else request.schema.errors(value)
        )
        if errors:
            request.refuse(errors)
            raise self._refusal(request, kwargs, schemas)
        return {**super()._validate_and_parse_args(**given), FIELD: value}

    def _refusal(
        self, request: TypedOutput, kwargs: dict[str, Any], schemas: dict[str, Any]
    ) -> ToolArgumentError:
        """The call's result: the errors. Recorded, as every call the agent made is."""

        from clio_agent.tools import execution  # noqa: PLC0415

        left = request.retries - request.corrections
        after = "Correct it and call submit again."
        if request.unmet:
            after = "No tries are left."
        elif not left:
            after += " This is the last try."
        reason = f"output does not match its schema:\n{request.told()}\n{after}"
        execution.notify_global_tool_observer(str(self.name), kwargs, "started")
        execution.notify_global_tool_observer(str(self.name), kwargs, "completed", reason)
        required = {name for name, schema in schemas.items() if "default" not in schema}
        return ToolArgumentError(str(self.name), reason, schemas, required)


def given_up(signature: Any, calls: Sequence[Any]) -> dict[str, Any] | None:
    """The outputs a loop ends with once the retries are used up, ``None`` before that.

    The prose answer of the refused ``submit`` is kept: it is the agent's own.
    """

    request = requested(signature)
    if request is None or not request.unmet:
        return None
    submits = [call for call in calls if call.name == "submit"]
    answer = submits[-1].input.get("answer") if submits else ""
    return {"answer": answer if isinstance(answer, str) else ""}


def carried(signature: Any, result: Any) -> dict[str, Any]:
    """The requested output of a flow's ``result``, for the turn's prediction."""

    value = getattr(result, FIELD, _MISSING) if requested(signature) is not None else _MISSING
    return {} if value is _MISSING else {FIELD: value}


# --------------------------------------------------------------------------- #
# the turn's end
# --------------------------------------------------------------------------- #


def settle(state: TurnState, pred: Any) -> None:
    """Record the turn's output on its message, or decide that it is missing.

    Missing, the agent is to be sent back (:func:`send_back`), or the turn fails with
    :data:`UNMET`. A turn that failed for another reason keeps that reason; ending with
    nothing at all is the one that is about the output too.
    """

    request = state.typed_output
    if request is None:
        return
    failed = state.error_info is not None and state.error_info.error != "empty_response"
    value = getattr(pred, FIELD, _MISSING) if pred is not None and not failed else _MISSING
    errors = [] if value is _MISSING else request.schema.errors(value)
    record: dict[str, Any] = {}
    if value is not _MISSING and not errors:
        record["value"] = value
    elif not failed and str(getattr(pred, "termination_reason", "") or "") not in _WAITING:
        _settle_missing(state, request, errors)
        record["errors"] = request.errors
    state.assistant_metadata[FIELD] = {"corrections": request.corrections, **record}


def _settle_missing(state: TurnState, request: TypedOutput, errors: list[dict[str, Any]]) -> None:
    from clio_agent.gact.types import ErrorInfo  # noqa: PLC0415

    flow = _own_flow(state)
    if not request.unmet:
        if flow:  # running it again would repeat its whole work, not correct its result
            request.unmet = True
            request.errors = errors or [_error(f"the agent's flow {flow!r} returned none")]
        else:
            request.refuse(errors or [_error("the agent ended its turn without submitting it")])
    if not request.unmet:
        request.sends_back = True
        state.error_info = None
        return
    shown = "; ".join(_line(error) for error in request.errors)
    noun = "retry" if request.corrections == 1 else "retries"
    details: dict[str, Any] = {"retries": request.corrections, "last_errors": request.errors}
    if flow:
        details["flow"] = flow
    state.error_info = ErrorInfo(
        error=UNMET,
        message=(
            f"The agent did not return a valid output after {request.corrections} {noun}: {shown}"
        ),
        details=details,
        recoverable=True,
    )


def _own_flow(state: TurnState) -> str:
    """The flow the turn ran in place of the agent's own loop (``react``), if any."""

    from clio_agent.flows.runner import flow_selection  # noqa: PLC0415

    if state.dynamic_agent_used is None:
        return ""
    selected = flow_selection(state.app, state.sid, state.dynamic_agent_used)
    flow = str(selected.get("id") or "react")
    return "" if flow == "react" else flow


def send_back(state: TurnState) -> StopLoopResult | None:
    """Queue the turn in which the agent corrects its output, when :func:`settle` asked.

    Called where Stop hooks are dispatched, and in their place: they judge the turn the
    agent ends on, and this is not it.
    """

    request = state.typed_output
    if request is None or not request.sends_back:
        return None
    from clio_agent import injections  # noqa: PLC0415
    from clio_agent.gact.hooks.stop_loop import StopLoopResult  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415
    from clio_agent.gact.session_input import accept_session_input  # noqa: PLC0415

    text = injections.render(
        CORRECTION_SOURCE, {"errors": request.told()}, app=state.app, session_id=state.sid
    )
    accept_session_input(
        state.app, state.sid, text or request.told(), metadata={CORRECTION_KEY: request.corrections}
    )
    _emit_semantic_event(
        state.app,
        state.sid,
        "output.correction.requested",
        turn_id=state.turn_id,
        trace_id=state.trace_id,
        summary="The turn ended without a valid output; the agent was sent back.",
        payload={
            "correction": request.corrections,
            "retries": request.retries,
            "errors": request.errors,
        },
    )
    return StopLoopResult(redrive=True, reason=text or "")


def _error(message: str) -> dict[str, Any]:
    return {"loc": [], "msg": message}


def _line(error: Mapping[str, Any]) -> str:
    where = ".".join(str(part) for part in error["loc"]) or FIELD
    return f"{where}: {error['msg']}"


__all__ = [
    "CORRECTION_KEY",
    "CORRECTION_SOURCE",
    "FIELD",
    "NOTE_SOURCE",
    "REQUEST_KEY",
    "STEER_KEY",
    "TypedOutput",
    "TypedSubmitTool",
    "UNMET",
    "carried",
    "given_up",
    "open_turn",
    "repeated_request",
    "request_metadata",
    "requested",
    "requested_by",
    "send_back",
    "settle",
    "turn_note",
    "with_output_field",
]
