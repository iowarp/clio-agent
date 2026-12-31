"""``ClioReAct`` -- clio's agent loop on DSPy 3.4's direct LM interface.

Each step is ONE ``lm(dspy.lm15.Request)`` call -- no ``dspy.Predict``, no adapter, no
field format. The request carries the expert's system prompt (or the signature's
instructions), shared guidance for its declared tools, the task as one user message,
every earlier step of this turn
as typed messages, and the tools as native function tools (``submit`` among them, unless
the agent has no other tool and only an answer to give). The reply comes back typed: thinking (with the provider's
continuation state, sent back as-is on the next call), the visible text (shown as
written), and tool calls. Codex direct sends them as native function tools too; only
the Claude Code engine, whose transport has no native tools, carries them as text
inside the engine (``text_block``). The loop is the same for every provider.

Per step:

1. **boundary** -- cancellation (a typed ``_TurnCancelled``), then the proactive
   compaction trigger;
2. **context** -- the head plus the ARC live plane folded into typed messages
   (:func:`~clio_agent.gact.agents.clio_react_record.fold_steps`), or the loop's own
   step list when there is no ARC scope; a plane read failure is a typed turn failure;
3. **call** -- streamed on the one persistent LM loop (connections are reused across
   steps): text deltas to the transcript lane, thinking to the thinking lane, as they
   arrive;
4. **tools** -- a step's calls run concurrently, one worker each in a copy of the
   step's context; results keep call order. A terminal MCP protocol refusal or a
   cancellation raised by a tool escalates after the step is recorded;
5. **end** -- no tool call: the text is the answer (``direct_response``); ``submit``:
   its typed outputs; ``ask_user`` / ``plan_exit``: yield to the user;
   ``draft_alternatives``: the selected draft is the answer, or the turn yields the
   drafts to the user; ``max_iters`` (``<= 0`` unlimited) or ``context_window_exceeded``:
   stop; a too-long request is first compacted and sent once more (``compaction_overflow``).
   Nothing calls the model after the loop (``react-loop-completion-2026-09.md``).

Human-judged module variants collect their own common Core Question results.
Ordinary agent Questions remain inputs to the current conversation.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import inspect
import itertools
import logging
import threading
import uuid
import weakref
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import dspy
from dspy.lm15 import (
    CacheConfig,
    Config,
    ContextLengthError,
    FunctionTool,
    Message,
    Request,
    TextPart,
    ThinkingPart,
    ToolCallPart,
)
from dspy.utils.exceptions import AdapterParseError, ContextWindowExceededError

from clio_agent import injections
from clio_agent.errors import ClioError, MCPProtocolError
from clio_agent.flows.call_metadata import active_workflow_step
from clio_agent.gact import tool_input_stream
from clio_agent.gact.agents import append_only, typed_output
from clio_agent.gact.agents import clio_react_extract as extract
from clio_agent.gact.agents import clio_react_record as record
from clio_agent.gact.agents import clio_react_stream as stream
from clio_agent.gact.agents.clio_react_inputs import MEDIA_INPUTS as _MEDIA_INPUTS
from clio_agent.gact.agents.clio_react_inputs import SYSTEM_INPUT as _SYSTEM_INPUT
from clio_agent.gact.agents.clio_react_inputs import bind_task_inputs
from clio_agent.gact.agents.clio_react_media import _media_part, request_messages
from clio_agent.gact.agents.clio_react_recovery import recover_stream
from clio_agent.gact.agents.clio_react_stream_call import call_lm as _call_lm
from clio_agent.gact.agents.clio_react_submit import active_react_scope_safe, record_submit_audit
from clio_agent.gact.agents.clio_react_submit import submit_tool as _submit_tool
from clio_agent.gact.agents.step_clock import StepClock as _StepClock
from clio_agent.gact.agents.tool_call_dedupe import (
    collapse_identical,
    record_collapsed,
    with_repeat_notes,
)
from clio_agent.gact.agents.tool_concurrency import run_bounded
from clio_agent.gact.agents.typed_result import typed_result_requested
from clio_agent.gact.context import active_app
from clio_agent.gact.gate_decision import GateDecision
from clio_agent.gact.highway_writer import flush_session
from clio_agent.gact.injection_parts import emit_injection
from clio_agent.gact.plan_reasoning import PlanEffortSwitch
from clio_agent.hooks.step_end import Ended, step_ended
from clio_agent.hooks.user_prompt import HOOK_ANSWER
from clio_agent.lm.engines.text_tools import CALLABLE_TOOL_DEFS, CALLABLE_TOOLS, INVALID_TOOL_CALL
from clio_agent.lm.request_builder import sendable_lm_kwargs
from clio_agent.lm.request_config import config_from_lm_kwargs
from clio_agent.runtime.fresh_loop import run_in_new_loop
from clio_agent.tools.step_place import at_place

logger = logging.getLogger(__name__)

__all__ = ["ClioReAct"]

#: A submit output field's value flowed to the return contract (the final Prediction).
REACT_SUBMIT_FIELD_SUPPRESSED = "react_submit_field_suppressed"
#: The ``submit`` tool rejected a typed/missing final-output arg: the value did not flow.
REACT_SUBMIT_INVALID_OUTPUT = "react_submit_invalid_output"
_log = logging.getLogger(__name__)


#: The loop running in this context (a tool reads it: ``draft_alternatives`` runs the
#: same agent on the same task as tries).
_ACTIVE_LOOP: contextvars.ContextVar["_Loop | None"] = contextvars.ContextVar(
    "clio_react_active_loop", default=None
)
#: A forward that continues a forked line: its task is already on the scope, so it
#: records no new user message (a Refine try forked from the user's pick).
_CONTINUING: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "clio_react_continuing", default=False
)


def active_loop() -> "_Loop | None":
    """The :class:`ClioReAct` loop running in this context, if any."""
    return _ACTIVE_LOOP.get()


#: Every loop running now, in any context: a conversation tree's connector values
#: moving reaches the turns of all its sessions (``connector_values.move_tree_turns``).
_RUNNING: "weakref.WeakSet[_Loop]" = weakref.WeakSet()
_RUNNING_LOCK = threading.Lock()


def running_loops() -> "list[_Loop]":
    """The loops running now, over every session."""
    with _RUNNING_LOCK:
        return list(_RUNNING)


@contextlib.contextmanager
def continuing_fork() -> Iterator[None]:
    """Forwards inside continue their scope's line instead of opening a new task."""
    token = _CONTINUING.set(True)
    try:
        yield
    finally:
        _CONTINUING.reset(token)


class NoContextStoreError(ClioError):
    """The loop ran with no clio-core context plane (no app, ARC or react scope)."""

    reason = "no_context_store"

    def __init__(self) -> None:
        super().__init__(
            "ClioReAct needs clio-core as its context store: no app/ARC/react scope is bound",
            error_type=self.reason,
        )


class NoLanguageModelError(ClioError):
    """The loop ran with no LM bound (``dspy.context(lm=...)``)."""

    reason = "no_language_model"

    def __init__(self) -> None:
        super().__init__(
            "ClioReAct needs an LM bound with dspy.context(lm=...)", error_type=self.reason
        )


class ClioReAct(dspy.Module):
    """clio's agent loop (see the module docstring)."""

    def __init__(self, signature: Any, tools: Iterable[Any], max_iters: int = 20) -> None:
        super().__init__()
        self.signature: Any = dspy.ensure_signature(signature)
        if self.signature is None:
            raise ValueError("ClioReAct requires an output signature")
        self.max_iters = max_iters
        # The module's own LM, as on a DSPy predictor: ``dspy.BestOfN`` / ``dspy.Refine``
        # read it and set a per-rollout copy; unset, the context's LM is used.
        self.lm: Any = None
        self._clio_expert_id: str = ""
        # Tools that run but stay out of the request's tool list (a plugin change
        # held as a note: :mod:`clio_agent.gact.agents.prompt_basis`).
        self._clio_unlisted: frozenset[str] = frozenset()
        user_tools = [t if isinstance(t, dspy.Tool) else dspy.Tool(t) for t in tools]
        self.tools: dict[str, dspy.Tool] = {}
        for tool in user_tools:
            if not isinstance(tool.name, str) or not tool.name.strip():
                raise ValueError("Agent tools require an explicit nonempty name")
            self.tools[tool.name] = tool
        if "submit" in self.tools:
            raise ValueError("`submit` is reserved as the final-output tool.")
        # With no tools and only an answer to give, a reply is the answer: there is no
        # step to end, so the request lists no tool at all.
        typed = set(self.signature.output_fields) != {"answer"} or typed_result_requested()
        if self.tools or typed:
            self.tools["submit"] = _submit_tool(self.signature)

    def get_lm(self) -> Any:
        """The module's own LM (``None``: the context's LM is used)."""
        return self.lm

    def set_lm(self, lm: Any) -> None:
        """Bind this module to ``lm`` (a DSPy variant's per-rollout copy)."""
        self.lm = lm

    def forward(self, **input_args: Any) -> dspy.Prediction:
        """Run the loop for one expert turn (see the module docstring)."""
        from clio_agent.providers.stateful_common import stateful_scope  # noqa: PLC0415

        # A fresh stateful scope per forward: the stateful engines key their kept
        # conversations on it (Codex direct its WebSocket, Claude Code its session), and
        # the scope routes ARC-op resets to the conversations this forward drove.
        with stateful_scope():
            return _Loop(self, input_args).run()


# --------------------------------------------------------------------------- #
# The request pieces                                                          #
# --------------------------------------------------------------------------- #


def _function_tool(tool: dspy.Tool) -> FunctionTool:
    spec = tool.format_as_litellm_function_call()["function"]
    return FunctionTool(
        name=spec["name"],
        description=spec.get("description") or None,
        parameters=spec["parameters"],
    )


def _system(signature: Any, inputs: dict[str, Any], tools: Iterable[str] = ()) -> str:
    """The agent's composed prompt (capability guidance comes from its plugins' fragments)."""
    del tools
    if _SYSTEM_INPUT in inputs:  # an empty prompt is the agent's own: no system message
        return str(inputs[_SYSTEM_INPUT] or "").strip()
    return signature.instructions.strip()


def _head(signature: Any, inputs: dict[str, Any]) -> Message:
    """The task as one user message: the inputs as text, images/files as native parts."""
    parts: list[Any] = []
    lines: list[str] = []
    for name in signature.input_fields:
        if name in (_SYSTEM_INPUT, *_MEDIA_INPUTS) or name not in inputs:
            continue
        value = inputs[name]
        lines.append(str(value) if name == "question" else f"{name}: {value}")
    if lines:
        parts.append(TextPart(text="\n\n".join(lines)))
    for name in _MEDIA_INPUTS:
        for item in inputs.get(name) or []:
            parts.append(_media_part(item))
    return Message(role="user", parts=tuple(parts or [TextPart(text="")]))


def _with_cache_key(config: Config, lm: Any) -> Config:
    """Ask the provider to cache this conversation's growing prefix.

    ``prompt_cache_key`` (OpenAI Responses, Codex direct) is a routing hint: calls
    with the same key and prefix land on the same cache. The key is the
    conversation (GACT session + agent scope), so parallel agents never share one.
    Only an LM that declares ``_clio_prompt_cache_key`` gets it -- lm15 raises for a
    provider without the field. The Anthropic Messages API caches only what a block
    mark covers, so an LM that declares ``_clio_cache_history`` marks the last message
    of every request (``prefix="history"``): each step, and the compaction summarizer
    that continues it, reads the prefix the previous step wrote.
    """
    from clio_agent.gact import context as _ctx  # noqa: PLC0415

    if getattr(lm, "_clio_cache_history", False):
        config = dataclasses.replace(
            config, cache=dataclasses.replace(config.cache or CacheConfig(), prefix="history")
        )
    session = _ctx.active_session_id()
    scope = _ctx.run_keyed_scope(_ctx.active_react_scope())
    if not getattr(lm, "_clio_prompt_cache_key", False) or not session or not scope:
        return config
    cache = config.cache or CacheConfig()
    return dataclasses.replace(
        config, cache=dataclasses.replace(cache, key=f"clio:{session}:{scope}")
    )


@dataclass
class _CallOutcome:
    value: Any
    is_error: bool
    escalate: BaseException | None = None
    #: ``call:<session>/<call_id>``: the observer's record of this call, which the
    #: model sees with the result and can cite (the science log's sources).
    call_ref: str = ""
    #: Images/PDFs the call's script viewed (:mod:`clio_agent.gact.model_media`): they
    #: ride this call's result to the model.
    media: list[dict[str, Any]] = dataclasses.field(default_factory=list)


class _Loop:
    """One forward of :class:`ClioReAct`."""

    def __init__(self, agent: ClioReAct, input_args: dict[str, Any]) -> None:
        self.agent = agent
        self.max_iters = int(input_args.pop("max_iters", agent.max_iters))
        input_args.pop("history", None)
        self.inputs = bind_task_inputs(agent.signature, input_args)
        self.lm = agent.lm or dspy.settings.lm
        if self.lm is None:
            raise NoLanguageModelError()
        self.system = _system(agent.signature, self.inputs, agent.tools)
        self.head = _head(agent.signature, self.inputs)
        # The loaded tools this loop lists (a backend that calls only the tools it is sent).
        self._loaded: frozenset[str] = self._session_loaded()
        self.tools = self._listed_tools()
        self.config = _with_cache_key(config_from_lm_kwargs(sendable_lm_kwargs(self.lm)), self.lm)
        self.tool_media = str(getattr(self.lm, "_clio_tool_result_media", "native"))
        self.arc, self.session, self.scope = record.arc_scope()
        if self.arc is None:
            raise NoContextStoreError()
        self.plan_effort = PlanEffortSwitch(  # plan_enter mid-turn
            self.session, str(getattr(agent, "_clio_plan_effort", "") or "")
        )
        from clio_agent.gact.compaction import note_system_prompt  # noqa: PLC0415

        note_system_prompt(self.session, self.scope, self.system)
        self.recorder = record.StepRecorder(
            self.arc,
            self.session,
            self.scope,
            expert_id=str(getattr(agent, "_clio_expert_id", "") or ""),
        )
        append_only.bind(self)
        self.step = -1
        self.span = ""
        # A ``draft_alternatives`` call of this turn: settled once its step is recorded.
        self.variant_outcome: Any = None
        self.variant_claim = threading.Lock()
        from clio_agent.gact.compaction import AutoCompactionGuard  # noqa: PLC0415
        from clio_agent.gact.compaction_summarizer import loop_summarizer  # noqa: PLC0415

        # The checkpoint continues this loop's own request, so it reuses the cached prefix.
        self.autocompact = AutoCompactionGuard(
            summarize=loop_summarizer(lambda: self.lm, self._next_request), loop=self
        )

    def run(self) -> dspy.Prediction:
        from clio_agent.gact import context as _ctx  # noqa: PLC0415
        from clio_agent.gact.runtime.globals import _TurnCancelled  # noqa: PLC0415

        expert_span = uuid.uuid4().hex[:16]
        self.recorder.started(expert_span, self.inputs)
        state = getattr(_ctx.active_app(), "state", None)
        ledger = getattr(state, "messages", None)
        if ledger is not None and _ctx.active_react_run() < 0:
            sessions = getattr(state, "sessions", None)
            session = sessions.get(self.session) if sessions is not None else None
            primary = _ctx.current_turn().primary_agent_id or (
                getattr(session, "agent", {}).get("id", "main") if session is not None else ""
            )
            self.recorder.carry_over(
                ledger.get(self.session, []) or [],
                allow_transcript=self.scope == _ctx.run_keyed_scope(primary),
            )
        start = injections.fire("turn_start", {}, session_id=self.session)
        from clio_agent.gact.summon import expand_server_summons  # noqa: PLC0415

        added = expand_server_summons([*_ctx.turn_injections(), *start], self.agent)
        from clio_agent.gact.working_state import record_turn_injections  # noqa: PLC0415

        record_turn_injections(self.recorder, added)
        # The continuing flag is this forward's alone: anything it starts opens its own task.
        continue_token = _CONTINUING.set(False) if _CONTINUING.get() else None
        if continue_token is None:
            self.recorder.user_message(self.head)
        parent_token = _ctx.set_parent_span(expert_span)
        loop_token = _ACTIVE_LOOP.set(self)
        with _RUNNING_LOCK:
            _RUNNING.add(self)
        try:
            # A call whose result was never recorded gets the truth (outcome unknown)
            # before the first fold, which would otherwise refuse this scope every turn.
            from clio_agent.gact.agents.context_repair import (  # noqa: PLC0415
                repair_unanswered_calls,
            )

            repair_unanswered_calls(
                self.arc, self.session, self.scope, turn_id=self.recorder.turn_id
            )
            if (said := HOOK_ANSWER.get()) is not None and continue_token is None:
                return self._answered(said)
            steps = range(self.max_iters) if self.max_iters > 0 else itertools.count()
            for step in steps:
                self.step = step
                self.span = uuid.uuid4().hex[:16]
                step_token = _ctx.set_parent_span(self.span)
                ended: BaseException | None = None
                try:
                    done = self._one_step()
                except BaseException as exc:
                    ended = exc
                    raise
                finally:
                    tool_input_stream.end_step(ended)
                    _ctx.reset(step_token)
                if done is not None:
                    return done
            return self._stop("max_iters")
        except _TurnCancelled as exc:
            self.recorder.cancelled(exc)
            raise
        except ClioError as exc:
            self.recorder.failed(exc, self.step, self.span)
            raise
        finally:
            self.plan_effort.close()
            with _RUNNING_LOCK:
                _RUNNING.discard(self)
            _ACTIVE_LOOP.reset(loop_token)
            _ctx.reset(parent_token)
            if continue_token is not None:
                _CONTINUING.reset(continue_token)

    def _listed_tools(self) -> tuple[FunctionTool, ...]:
        from clio_agent.gact.agents.tool_settings import unlisted_tools  # noqa: PLC0415
        from clio_agent.hooks.turn_start import hidden  # noqa: PLC0415

        unlisted = unlisted_tools(self.agent) - getattr(self, "_loaded", frozenset())
        unlisted |= hidden(self.agent)  # a behavior left them out of the turn, loaded or not
        return tuple(_function_tool(t) for t in self.agent.tools.values() if t.name not in unlisted)

    def _reads_unlisted_calls(self) -> bool:
        """Whether the engine reads a call to a tool it was not sent (a text call block).

        A native function-calling engine (codex, LiteLLM) calls only the tools in its
        request, so a tool ``search_tools`` loaded must be listed there to be called.
        """
        return getattr(self.lm, "tool_protocol", "") == "text_block"

    def _session_loaded(self) -> frozenset[str]:
        """The session's loaded tools this loop lists from its first step."""
        if self._reads_unlisted_calls():
            return frozenset()
        from clio_agent.gact import context as _ctx  # noqa: PLC0415
        from clio_agent.gact.search_tools import loaded_tools  # noqa: PLC0415

        app, session_id = _ctx.active_app(), _ctx.active_session_id() or ""
        if app is None or not session_id:
            return frozenset()
        return loaded_tools(app, session_id) & frozenset(self.agent.tools)

    def list_loaded(self, names: Iterable[str]) -> None:
        """``search_tools`` loaded ``names``: list them from the next step, for an engine
        that calls only the tools it is sent (a text call-block engine calls them unlisted
        and keeps its cached tool list)."""
        if self._reads_unlisted_calls():
            return
        new = (frozenset(names) & frozenset(self.agent.tools)) - self._loaded
        if not new:
            return
        self._loaded |= new
        self.tools = self._listed_tools()
        from clio_agent.runtime import trace  # noqa: PLC0415

        trace.event("TOOLS", "tools_loaded_listed names=%s", ",".join(sorted(new)))

    def _refresh_tools(self) -> None:
        """A plugin joining with ``compact``, then MCP ``tools/list_changed`` (owner:
        :func:`clio_agent.gact.agents.turn_rebuild.refresh_running_tools`)."""
        from clio_agent.gact.agents.turn_rebuild import refresh_running_tools  # noqa: PLC0415

        refresh_running_tools(self)

    def _arrivals(self, *, human_only: bool = False) -> bool:
        """Inspect Core-pending arrivals; only the next input commit delivers them."""
        from clio_agent.gact import context

        owner = getattr(getattr(context.active_app(), "state", None), "conversations", None)
        if owner is None or context.current().react_run >= 0:
            return False
        return any(
            not human_only or item.kind in {"human", "composer"}
            for item in owner.mail.stage(owner.caller(self.session)).items
        )

    def _one_step(self) -> dspy.Prediction | None:
        from clio_agent.gact import context as _ctx  # noqa: PLC0415
        from clio_agent.gact.compaction import maybe_autocompact  # noqa: PLC0415
        from clio_agent.gact.compaction_overflow import (  # noqa: PLC0415
            carry_refusal,
            compact_after_overflow,
        )
        from clio_agent.hooks.turn_start import say_again  # noqa: PLC0415

        _raise_if_cancelled()
        from clio_agent.gact.run_limits import check_before_step  # noqa: PLC0415

        check_before_step(active_app(), self.session)  # a script's max_turns / budget
        clock = _StepClock()  # CLIO's own time around the model call (stream audit)
        self._arrivals()
        self._refresh_tools()
        if (lm := self.plan_effort.switch(self.lm)) is not self.lm:
            self.lm = lm
            self.config = _with_cache_key(config_from_lm_kwargs(sendable_lm_kwargs(lm)), lm)
        compacted = self.autocompact.compaction_id
        maybe_autocompact(self.autocompact)
        from clio_agent.gact import working_state  # noqa: PLC0415

        if self.autocompact.compaction_id != compacted:
            working_state.reinject_after_compaction(self.recorder)
            say_again(self)
        working_state.offer_person_edit(self.recorder)
        clock.mark("prep")
        attempt = 0

        def request() -> Request:
            nonlocal attempt
            clock.mark("")
            flush_session(active_app(), self.recorder.session)  # last step's records first
            clock.mark("flush")
            self.recorder.commit_input(self.step, attempt=attempt)
            append_only.record_changes(self)
            clock.mark("commit")
            attempt += 1
            built = self._next_request()
            clock.mark("build")
            return built

        callable_token = CALLABLE_TOOLS.set(frozenset(self.agent.tools))
        defs_token = CALLABLE_TOOL_DEFS.set(self.agent.tools)
        try:
            try:
                response = recover_stream(self.lm, request, _call_lm, _raise_if_cancelled)
            except (ContextWindowExceededError, ContextLengthError):
                # Too long for the model: compact and send the step once more.
                if not compact_after_overflow(self.autocompact, self.lm):
                    raise
                working_state.reinject_after_compaction(self.recorder)
                say_again(self)
                response = recover_stream(self.lm, request, _call_lm, _raise_if_cancelled)
        except (ContextWindowExceededError, ContextLengthError) as exc:
            return carry_refusal(self._stop("context_window_exceeded"), exc)
        finally:
            CALLABLE_TOOLS.reset(callable_token)
            CALLABLE_TOOL_DEFS.reset(defs_token)
        if response.finish_reason == "length":
            # A cut-off reply is not an answer or a complete call: a typed turn failure.
            from clio_agent.lm.policy import LMOutputTruncatedError  # noqa: PLC0415

            raise LMOutputTruncatedError(self.lm.model)
        thinking, text, origin = stream.reply_thinking_and_text(response)
        calls = [p for p in response.message.parts if isinstance(p, ToolCallPart)]
        if not calls:
            clock.mark("")
            self._record(text, thinking, calls, {}, origin)
            clock.mark("record")
            clock.report(self.recorder.session, self.step, 0)
            ended = step_ended(self, text=text, thinking=thinking, rows=())
            if (
                ended is None
                and (self.max_iters <= 0 or self.step + 1 < self.max_iters)
                and self._arrivals()
            ):
                # Feedback accepted during this model call must be considered
                # before closing the turn, even if that call chose no tools.
                return None
            return self._end({"answer": text}, "direct_response", self.step + 1)
        if self._arrivals(human_only=True):
            # Already streamed prose precedes the newly delivered human message.
            # These calls were proposals, not executions: replan before opening
            # tool spans or recording calls that never ran.
            if text or thinking:
                self._record(text, thinking, [], {}, origin)
            _log.info("Tool proposal superseded by steer at step=%s", self.step)
            return None
        calls, repeats = collapse_identical(calls)  # identical copies run once, noted
        record_collapsed(active_app(), self.recorder.session, calls, repeats)
        thought_token = _ctx.set_step_thought(text, "".join(t.text for t in thinking))
        try:
            from clio_agent.tools.stall_watch import watch  # noqa: PLC0415

            with watch("react_step_open", ",".join(c.name for c in calls)):
                self.recorder.step_open(self.step, self.span, text, calls)
            _raise_if_cancelled()
            outcomes = with_repeat_notes(calls, self._execute(calls), repeats)
        finally:
            _ctx.reset(thought_token)
        results = {c.id: (o.value, o.is_error) for c, o in zip(calls, outcomes, strict=True)}
        refs = {c.id: o.call_ref for c, o in zip(calls, outcomes, strict=True) if o.call_ref}
        media = {c.id: o.media for c, o in zip(calls, outcomes, strict=True) if o.media}
        clock.mark("")
        self._record(text, thinking, calls, results, origin, refs, media)
        clock.mark("record")
        clock.report(self.recorder.session, self.step, len(calls))
        for outcome in outcomes:
            if outcome.escalate is not None:
                raise outcome.escalate
        rows = [
            {
                "call_id": refs.get(c.id, "").rpartition("/")[2],
                "name": c.name,
                "args": dict(c.input),
                "result": o.value,
                "ok": not o.is_error,
            }
            for c, o in zip(calls, outcomes, strict=True)
            if c.name != "submit"  # with which the agent ends its turn: no tool call
        ]
        ended = step_ended(self, text=text, thinking=thinking, rows=rows)
        done = self._finish_step(calls, outcomes)
        return self._ended_by(ended, text) if done is None and ended is not None else done

    def _ended_by(self, ended: Ended, text: str) -> dspy.Prediction:
        """A behavior ends the turn after this step: the person reads its reason."""
        from clio_agent.lm.model_said import notice  # noqa: PLC0415

        notice("hook_turn_finished", ended.text, by=list(ended.by), reason=ended.reason)
        answer = "\n\n".join(filter(None, (text.strip(), ended.text)))
        self.recorder.completed({"answer": answer}, self.step + 1)
        return self._prediction({"answer": answer}, "hook_finished")

    def _answered(self, text: str) -> dspy.Prediction:
        """The turn's reply that a behavior gave: recorded as the agent's, no model is asked."""
        self.step, self.span = 0, uuid.uuid4().hex[:16]
        flush_session(active_app(), self.recorder.session)
        self.recorder.commit_input(self.step, alone=True)
        self._record(text, [], [], {})
        self.recorder.completed({"answer": text}, 1)
        return self._prediction({"answer": text}, "hook_answered")

    def _finish_step(
        self, calls: list[ToolCallPart], outcomes: list[_CallOutcome]
    ) -> dspy.Prediction | None:
        final = self._submitted(calls, outcomes)
        if self.variant_outcome is not None:
            answer = self.variant_outcome.settle()
            if answer is None:  # the drafts went to the user: the turn yields
                return self._prediction({}, "draft_alternatives_yield")
            self.recorder.completed({"answer": answer}, self.step + 1)
            return self._prediction({"answer": answer}, "variant_selected")
        if final is not None:
            if (self.max_iters <= 0 or self.step + 1 < self.max_iters) and self._arrivals():
                return None
            self.recorder.completed(final, self.step + 1)
            return self._prediction(final, "submit")
        if (kept := typed_output.given_up(self.agent.signature, calls)) is not None:
            self.recorder.completed(kept, self.step + 1)
            return self._prediction(kept, typed_output.UNMET)
        _raise_if_cancelled()
        return None

    def _context(self) -> list[Message]:
        return self.recorder.read_steps()

    def _next_request(self) -> Request:
        """The request for the context as it stands (commits and records nothing)."""
        request = Request(
            model=self.lm.model,
            system=self.system or None,  # an empty prompt sends no system message
            messages=tuple(request_messages(self._context(), self.lm, self.tool_media)),
            tools=self.tools,
            config=self.config,
        )
        return append_only.carry(self, request)

    def _execute(self, calls: list[ToolCallPart]) -> list[_CallOutcome]:
        """Run the step's calls concurrently on the bounded pool; in call order."""
        if len(calls) == 1:
            return [self._call(calls[0])]
        step = f"step_{uuid.uuid4().hex[:12]}"

        def run(placed: tuple[int, ToolCallPart]) -> _CallOutcome:
            with at_place(step, placed[0]):
                return self._call(placed[1])

        return run_bounded(list(enumerate(calls)), run, thread_name_prefix="clio-tool")

    def _call(self, call: ToolCallPart) -> _CallOutcome:
        if call.name == INVALID_TOOL_CALL:
            return _CallOutcome(
                "Your tool_calls block could not be read: "
                f"{call.input.get('error')}. Send the calls again as one valid block.",
                True,
            )
        from clio.hooks.words import CallOrigin  # noqa: PLC0415
        from clio_agent.gact.agents.tool_settings import call_refusal  # noqa: PLC0415
        from clio_agent.gact.runtime.tool_permission_layers import native_gate  # noqa: PLC0415

        if refusal := call_refusal(self.agent, call.name):
            return _CallOutcome(refusal, True)
        tool = self.agent.tools.get(call.name)
        if tool is None:
            return _CallOutcome(f"Unknown tool: {call.name}", True)
        from clio_agent.gact.artifacts.observer_bridge import MODEL_CALL_SLOT  # noqa: PLC0415
        from clio_agent.gact.model_media import CALL_MEDIA, SCRIPT_MEDIA  # noqa: PLC0415
        from clio_agent.gact.science_log.lineage import call_reference  # noqa: PLC0415
        from clio_agent.gact.tool_observation import (  # noqa: PLC0415
            INLINE_COLLECTION,
            collected_observation,
        )
        from clio_agent.injections.tool_guidance import after_tool_result  # noqa: PLC0415
        from clio_agent.tools import tool_observation as calls  # noqa: PLC0415
        from clio_agent.tools.tool_hooks import CALL_ORIGIN  # noqa: PLC0415

        shown_as = tool_input_stream.reserved_call_id(str(call.id or ""))
        slot: dict[str, str] = {"model_call_id": str(call.id or "")}  # links started work
        problem = "" if call.name == "submit" else tool_input_stream.unreadable(call.input, tool)
        carried: list[Any] = []
        media: list[dict[str, Any]] = []
        slot_token = MODEL_CALL_SLOT.set(slot)
        carried_token = INLINE_COLLECTION.set(carried)  # task outcomes the reply carries
        media_token = CALL_MEDIA.set(media)  # what this call's script viewed
        script_token = SCRIPT_MEDIA.set(None)  # this call is direct, whatever ran it
        origin_token = CALL_ORIGIN.set(CallOrigin.agent)  # also in a subagent a flow started
        try:
            if problem:  # nobody is asked about it, and the tool never sees it
                with calls.call_identity_scope(shown_as):
                    raw = str(call.input["partial_json"])
                    return _CallOutcome(
                        tool_input_stream.refuse_unreadable(call.name, raw, problem), True
                    )
            with (
                calls.call_identity_scope(shown_as),
                injections.collect() as told,
                native_gate(tool, call.name, call.input) as decision,
            ):
                outcome = self._decided_call(call.name, call.input, tool, decision)
        finally:
            CALL_ORIGIN.reset(origin_token)
            SCRIPT_MEDIA.reset(script_token)
            CALL_MEDIA.reset(media_token)
            INLINE_COLLECTION.reset(carried_token)
            MODEL_CALL_SLOT.reset(slot_token)
        outcome.media = list(media)
        if not outcome.is_error:
            outcome.value = collected_observation(outcome.value, carried)
        outcome.value, guidance = after_tool_result(
            call.name, dict(decision.arguments or call.input), outcome.value, outcome.is_error
        )
        told.extend(guidance)
        if slot.get("call_id"):
            outcome.call_ref = call_reference(self.recorder.session, slot["call_id"])
        # What the harness told the agent about this call is shown to the user too.
        for source, text in told:
            emit_injection(source, text, call_id=call.id, agent_id=self.recorder.expert_id)
        return outcome

    def _decided_call(
        self, name: str, asked: Mapping[str, Any], tool: dspy.Tool, decision: GateDecision
    ) -> _CallOutcome:
        """Obey the gate: refuse the call, run it as decided, or take the answer it carries.

        An MCP tool's own call path fires its hooks; a built-in's are this caller's.
        """
        from clio_agent.gact.runtime.tool_permission_layers import hooked_here  # noqa: PLC0415
        from clio_agent.tools import tool_hooks  # noqa: PLC0415
        from clio_agent.tools.execution import current_tool_runtime  # noqa: PLC0415
        from clio_agent.tools.tool_observation import noted  # noqa: PLC0415

        if decision != "allow":
            return _CallOutcome(decision.message, True)
        args = dict(decision.arguments if decision.arguments is not None else asked)
        said = [decision.note]
        if decision.answered:
            observer = current_tool_runtime().tool_observer
            tool_hooks.hook_answer(observer, name, args, decision.result)
            outcome = _CallOutcome(decision.result, False)
            said.append(tool_hooks.answered_note())
        else:
            outcome = noted(self._run_tool(name, args, tool))
            if decision.changed:
                said.append(tool_hooks.arguments_note(args))
        if hooked_here(tool, name) and outcome.escalate is None:
            made = tool_hooks.native_observation(
                name,
                args,
                outcome.value,
                is_error=outcome.is_error,
                synthetic=decision.answered,
            )
            outcome.value, outcome.is_error = made.read(), made.failed
        outcome.value = tool_hooks.with_notes(said, outcome.value)
        return outcome

    def _run_tool(self, name: str, args: dict[str, Any], tool: dspy.Tool) -> _CallOutcome:
        from clio_agent.gact.runtime.globals import _TurnCancelled  # noqa: PLC0415
        from clio_agent.tools.mcp_errors import typed_mcp_protocol_error  # noqa: PLC0415
        from clio_agent.tools.result_errors import (  # noqa: PLC0415
            declared_failure,
            observed_value,
        )

        try:
            if inspect.iscoroutinefunction(getattr(tool, "func", None)):
                # The worker thread has no running loop; the task copies this context.
                value = run_in_new_loop(tool.acall(**args))
            else:
                value = tool(**args)
            # The call's own verdict: a native ToolFailure or an MCP isError, never its words.
            # The verdict lives on the outcome; the recorded value is plain.
            return _CallOutcome(observed_value(value), declared_failure(value))
        except Exception as err:  # noqa: BLE001 - a tool error is the model's observation
            refusal = err if isinstance(err, MCPProtocolError) else typed_mcp_protocol_error(err)
            escalate = (
                refusal
                if refusal is not None
                else (err if isinstance(err, _TurnCancelled) else None)
            )
            # The model reads the reason; where it was raised is for the log.
            logger.info("tool call failed tool=%s reason=tool_raised", name, exc_info=err)
            return _CallOutcome(f"Execution error in {name}: {_reason(err)}", True, escalate)

    def _submitted(
        self, calls: list[ToolCallPart], outcomes: list[_CallOutcome]
    ) -> dict[str, Any] | None:
        """The typed final outputs of a successful ``submit`` in this step, audited."""
        final: dict[str, Any] | None = None
        agent_id = active_react_scope_safe()
        for call, outcome in zip(calls, outcomes, strict=True):
            if call.name != "submit":
                continue
            if outcome.is_error:
                record_submit_audit(
                    REACT_SUBMIT_INVALID_OUTPUT,
                    agent_id=agent_id,
                    field="submit",
                    text=str(outcome.value),
                    suppressed=False,
                )
            elif isinstance(outcome.value, dict):
                final = outcome.value
        for field, value in (final or {}).items():
            record_submit_audit(
                REACT_SUBMIT_FIELD_SUPPRESSED,
                agent_id=agent_id,
                field=field,
                text=value if isinstance(value, str) else _json_text(value),
                suppressed=True,
            )
        return final

    def _record(
        self,
        text: str,
        thinking: list[ThinkingPart],
        calls: list[ToolCallPart],
        results: dict[str, tuple[Any, bool]],
        origin: tuple[str, bool] = ("", True),
        refs: dict[str, str] | None = None,
        media: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        self.recorder.step_done(
            self.step,
            self.span,
            text=text,
            thinking=thinking,
            calls=calls,
            results=results,
            thinking_source=origin[0],
            thinking_complete=origin[1],
            refs=refs,
            media=media,
        )
        from clio_agent.gact.explore_nudge import note_reading_run  # noqa: PLC0415
        from clio_agent.gact.finish_reminder import note_finish_check  # noqa: PLC0415
        from clio_agent.gact.view_nudge import note_call_run  # noqa: PLC0415
        from clio_agent.gact.working_state import note_stale_plan  # noqa: PLC0415

        names = [call.name for call in calls]
        note_stale_plan(self, names)
        note_reading_run(self, names)
        note_call_run(self, names)
        note_finish_check(self, names)

    def _stop(self, reason: str) -> dspy.Prediction:
        steps = self.max_iters if reason == "max_iters" and self.max_iters > 0 else self.step + 1
        return self._end({}, reason, steps)

    def _end(self, outputs: dict[str, Any], reason: str, steps: int) -> dspy.Prediction:
        """Close the loop; after a long one, DSPy's extract fills the missing outputs.

        A workflow step fills a missing ``workflow_state`` on a short answer too.
        Other outputs still wait for the normal step floor. The fold reads that
        field, and a direct answer does not carry it.
        """
        missing = extract.missing_outputs(
            self.agent.signature,
            outputs,
            reason,
            steps,
            workflow_step=active_workflow_step() is not None,
        )
        if missing:
            _raise_if_cancelled()
            try:
                outputs = {
                    **outputs,
                    **extract.extract(
                        self.agent.signature, self.inputs, self._context(), missing, self.lm
                    ),
                }
            except AdapterParseError:
                # The answer has already streamed into the conversation. A
                # malformed optional extract must not turn that answer and its
                # rendered surfaces into a failed turn. With no answer (for
                # example max_iters), the extract remains required.
                if reason != "direct_response" or not outputs.get("answer"):
                    raise
                _log.warning(
                    "Optional agent output extraction failed; retaining the direct answer",
                    exc_info=True,
                )
                missing = []
        self.recorder.completed(outputs, steps, extracted=missing)
        return self._prediction(outputs, reason)

    def _prediction(self, outputs: dict[str, Any], reason: str) -> dspy.Prediction:
        # The agent's messages are what clio-core holds for its scope: one source.
        prediction = dspy.Prediction(
            **outputs,
            messages=self._context(),
            termination_reason=reason,
            assignment_disposition=getattr(outputs, "assignment_disposition", None),
        )
        from clio_agent.arc.task_types import ContextBoundary

        view = self.recorder.arc.context_view(self.recorder.session, self.recorder.scope)
        prediction.clio_context_boundary = ContextBoundary(
            session_id=self.recorder.session,
            scope=self.recorder.scope,
            logical_time=max((row.logical_time for row in view.segments), default=0),
        )
        return prediction


# --------------------------------------------------------------------------- #
# helpers                                                                     #
# --------------------------------------------------------------------------- #
def _raise_if_cancelled() -> None:
    """Typed cooperative cancellation at a loop boundary."""
    from clio_agent.agent import cancellation_requested  # noqa: PLC0415

    if cancellation_requested():
        raise _turn_cancelled()


def _turn_cancelled() -> BaseException:
    """The typed cooperative cancellation of the active session's turn."""
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import (  # noqa: PLC0415
        _cancelled_error_info,
        _TurnCancelled,
    )

    return _TurnCancelled(
        _cancelled_error_info(_ctx.active_session_id(), execution_cancellation="cooperative")
    )


def _reason(err: BaseException) -> str:
    """What a failed call's error says: its name and message, each error of a group."""
    if isinstance(err, BaseExceptionGroup):
        return "; ".join(_reason(inner) for inner in err.exceptions)
    message = str(err).strip()
    if not message and err.__cause__ is not None:
        return f"{type(err).__name__}: {_reason(err.__cause__)}"
    return f"{type(err).__name__}: {message}" if message else type(err).__name__


def _json_text(value: Any) -> str:
    import json  # noqa: PLC0415

    try:
        return json.dumps(value, default=str)
    except (TypeError, ValueError):
        return str(value)
