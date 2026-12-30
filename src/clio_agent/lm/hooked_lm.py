"""BeforeModel / AfterModel via a per-request ``dspy.LM`` wrapper (P2.4, #1072).

The two model hook events fire at the **LM boundary**, not a turn-level seam: a
turn makes N model requests (every ReAct step, every repair sample), so a
``streaming.py``/``turn_forward.py`` hook would fire ONCE per turn and miss N-1
requests. A custom ``dspy.LM`` injected via ``dspy.context(lm=HookedLM(real_lm))``
gives the correct **per-request** granularity — the whole point of P2.4.

On each model request (``__call__`` / ``acall`` — the entry the DSPy adapter
invokes per LM call) the wrapper:

* fires ``before_model`` with the request as a view (:mod:`clio_agent.hooks._requests`).
  The hooks may answer in the model's place, route the request to another model, change
  the view or the parameters, or refuse it;
* calls the real (or routed) LM unless a hook answered;
* fires ``after_model`` with the reply — a hook may look at it or rewrite what enters
  context (never the fact the call ran).

When no ``BeforeModel``/``AfterModel`` hook is configured the wrapper is never
installed (:func:`wrap_lm_with_hooks` returns the inner LM unchanged): pure
pass-through, zero overhead, byte-identical output to today.

Statelessness (RULE 4 — no fifth store): the wrapper rides the server's dispatcher
(:mod:`clio_agent.hooks.engine`) and the module-level route resolver. It holds no
per-session state of its own.

The concrete ``HookedLM`` class is built lazily (:func:`hooked_lm_cls`) so it can
subclass ``dspy.BaseLM`` — which ``dspy.Predict`` requires via
``isinstance(lm, BaseLM)`` — without paying a top-level ``import dspy`` on the boot
path.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from clio.hooks import On
from clio.hooks.actions import Route
from clio.hooks.events import AfterModelEvent, BeforeModelEvent
from clio.hooks.view import ToolCallPart
from clio.hooks.words import ChangeField, Power
from clio_agent.hooks import HookFailure, HookOutcome, engine
from clio_agent.hooks._reasons import record_hook_reason
from clio_agent.hooks._requests import rebuilt, view_of

if TYPE_CHECKING:  # pragma: no cover
    import dspy

_dspy_cache: Any = None

#: What this wrapper cannot do with a reply: repeat the request, or take calls out of it.
_AFTER_LACKS = frozenset({Power.again, ChangeField.calls})


def _dspy() -> Any:
    """Return the dspy module, importing it lazily (mirrors the lm.factory pattern)."""

    global _dspy_cache  # noqa: PLW0603
    if _dspy_cache is None:
        import dspy  # noqa: PLC0415

        _dspy_cache = dspy
    return _dspy_cache


#: A route resolver maps a ``model_override`` name to a concrete ``dspy.BaseLM`` (or
#: ``None`` when it cannot resolve the name — a typed degradation, never a silent
#: reroute). Installed process-wide, mirroring the dispatcher's global wiring so no
#: new store appears (RULE 4).
RouteResolver = Callable[[str], "dspy.BaseLM | None"]
_ROUTE_RESOLVER: RouteResolver | None = None


def effective_lm_for_call(wrapper: Any, default: Any = None) -> Any:
    """Return this wrapper invocation's real target, never another call's target."""

    return getattr(wrapper, "_last_effective_lm", None) or default


def install_model_route_resolver(resolver: RouteResolver | None) -> None:
    """Install (or clear) the process-global model-route resolver (P2.4 routing)."""

    global _ROUTE_RESOLVER  # noqa: PLW0603
    _ROUTE_RESOLVER = resolver


def get_model_route_resolver() -> RouteResolver | None:
    """Return the installed process-global route resolver, or ``None``."""

    return _ROUTE_RESOLVER


class HookDeniedModelCall(Exception):
    """A ``BeforeModel`` hook denied an outgoing model request (typed, never silent).

    Distinct from a provider/transport failure: it means a *governance* hook
    refused the request. Carries the merged deny ``reason`` so the block is
    diagnosable and never reads as a model error.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason or "BeforeModel hook denied the model request")
        self.reason = reason


def _coerce_outputs(response: Any) -> list[Any]:
    """Coerce a hook ``llm_response`` into the ``list[dict|str]`` shape DSPy expects.

    ``dspy.BaseLM.__call__`` returns a list of per-choice outputs (a bare string
    when a choice has only text, else a dict). A hook may hand back that list
    directly, a single string, or a single dict — all are normalised to a list so
    the adapter downstream never sees a scalar where it expects a sequence.
    """

    if isinstance(response, (list, tuple)):
        return list(response)
    return [response]


def _is_typed(prompt: Any) -> bool:
    """The agent loop's ``lm(Request)`` call (not the adapter's ``messages=`` call)."""
    return hasattr(prompt, "messages") and hasattr(prompt, "config") and hasattr(prompt, "model")


def _show_hook(piece: str, **variables: Any) -> None:
    """Record a model-hook effect for the user (an ``injection`` part in the turn): the
    reminder ``hook_<piece>`` (:mod:`clio_agent.tools.harness_notes`)."""
    from clio_agent.gact.injection_parts import emit_injection  # noqa: PLC0415
    from clio_agent.tools.harness_notes import hook_note  # noqa: PLC0415

    emit_injection("hook", hook_note(piece, **variables))


def _where() -> dict[str, Any]:
    """The conversation and the turn a request belongs to."""
    sid, turn_id, cwd = _resolve_call_context()
    return {"session_id": sid, "turn_id": turn_id, "cwd": cwd}


def _typed_event(inner: Any, request: Any) -> BeforeModelEvent:
    """The event of the agent loop's typed request."""
    import dataclasses  # noqa: PLC0415

    from clio_agent.lm.call_trace import _system_text  # noqa: PLC0415

    params = {
        f.name: getattr(request.config, f.name)
        for f in dataclasses.fields(request.config)
        if f.name != "extensions" and getattr(request.config, f.name) not in (None, (), {})
    }
    return BeforeModelEvent(
        **_where(),
        view=view_of(
            request.messages,
            system=_system_text(request.system) if request.system else "",
            tools=request.tools,
        ),
        model=str(getattr(inner, "model", "") or request.model),
        params={
            k: v if isinstance(v, (str, int, float, bool)) else str(v) for k, v in params.items()
        },
    )


def _typed_response(request: Any, text: str) -> Any:
    """A synthesized assistant reply (text only) as a typed ``Response``."""
    from dspy.lm15 import Message, Response, TextPart, Usage  # noqa: PLC0415

    return Response(
        id=None,
        model=request.model,
        message=Message.assistant([TextPart(text=text)]),
        finish_reason="stop",
        usage=Usage(),
    )


def _response_text(response: Any) -> str:
    return "".join(p.text for p in response.message.parts if getattr(p, "type", "") == "text")


def _rewritten(response: Any, rewritten: str) -> Any:
    """An AfterModel rewrite: the visible text replaced; thinking and tool calls kept."""
    import dataclasses  # noqa: PLC0415

    from dspy.lm15 import Message, TextPart  # noqa: PLC0415

    kept = [p for p in response.message.parts if getattr(p, "type", "") != "text"]
    text = TextPart(text=rewritten)
    thinking = [p for p in kept if getattr(p, "type", "") == "thinking"]
    rest = [p for p in kept if getattr(p, "type", "") != "thinking"]
    return dataclasses.replace(
        response, message=Message(role="assistant", parts=(*thinking, text, *rest))
    )


def _patched_request(request: Any, before: BeforeModelEvent, after: BeforeModelEvent) -> Any:
    """``request`` with what hooks changed between the two events."""
    import dataclasses  # noqa: PLC0415

    from dspy.lm15 import Message, TextPart  # noqa: PLC0415

    if after.view != before.view:
        messages = rebuilt(
            request.messages,
            before.view,
            after.view,
            lambda role, text: Message(role=role, parts=(TextPart(text=text),)),  # type: ignore[arg-type]
        )
        request = dataclasses.replace(request, messages=tuple(messages))
    if params := _changed_params(before, after):
        known = {f.name for f in dataclasses.fields(request.config)}
        if unknown := sorted(set(params) - known):
            record_hook_reason("hook_patch_params_unmapped", params=unknown)
        config = dataclasses.replace(
            request.config, **{k: v for k, v in params.items() if k in known}
        )
        request = dataclasses.replace(request, config=config)
    return request


def _changed_params(before: BeforeModelEvent, after: BeforeModelEvent) -> dict[str, Any]:
    old = before.params
    return {k: v for k, v in after.params.items() if k not in old or old[k] != v}


def _with_model(request: Any, model: str) -> Any:
    import dataclasses  # noqa: PLC0415

    return request if request.model == model else dataclasses.replace(request, model=model)


_HOOKED_LM_CLS: Any = None


class _HookedLMBehaviour:
    """The per-request ``BeforeModel``/``AfterModel`` dance over an inner LM.

    Delegates every real behaviour (provider transport, streaming/token-liveness,
    the ``lm.call`` trace, transient retry) to the inner ``dspy.BaseLM``; only the
    hook logic lives here. Combined with ``dspy.BaseLM`` in :func:`hooked_lm_cls`
    so ``isinstance(lm, dspy.BaseLM)`` holds and adapters can read
    ``model``/``kwargs``/``supports_*`` off the wrapper (delegated to the inner).

    Defined at module level (not inside :func:`_hooked_lm_mixin`) because it does
    NOT itself subclass ``dspy.BaseLM`` — it is only combined with ``dspy.BaseLM``
    lazily in :func:`hooked_lm_cls`, so this class carries no top-level ``dspy``
    import cost on the boot path.
    """

    # Mirror ``dspy.LM``'s class attribute so the base-LM typed-migration probe
    # never trips for the wrapper.
    forward_contract = "legacy"

    def __init__(self, inner: Any, *, route_resolver: RouteResolver | None = None) -> None:
        self._inner = inner
        # A per-instance resolver overrides the process-global one (tests + any
        # future per-turn routing table); ``None`` falls back to the global.
        self._route_resolver = route_resolver
        self._last_effective_lm: Any = None

    # ----------------------------------------------------------------- #
    # Identity / capability delegation (dspy reads these off the lm).     #
    # ----------------------------------------------------------------- #
    def __getattr__(self, name: str) -> Any:
        # Reached only when normal lookup fails: delegate to the inner LM so
        # ``model``/``kwargs``/``history``/``model_type``/``cache``/
        # ``num_retries``/``callbacks`` and any un-overridden method resolve to
        # the real backend.
        if name in ("_inner", "_route_resolver"):
            raise AttributeError(name)
        return getattr(self._inner, name)

    @property
    def supports_function_calling(self) -> bool:
        return bool(getattr(self._inner, "supports_function_calling", False))

    @property
    def supports_reasoning(self) -> bool:
        return bool(getattr(self._inner, "supports_reasoning", False))

    @property
    def supports_response_schema(self) -> bool:
        return bool(getattr(self._inner, "supports_response_schema", False))

    @property
    def supported_params(self) -> set[str]:
        return set(getattr(self._inner, "supported_params", set()) or set())

    def copy(self, **kwargs: Any) -> Any:
        """Return a wrapper over a copy of the inner LM, preserving the resolver.

        DSPy copies the bound LM in some paths (rollout/temperature bumps).
        Re-wrapping keeps the hook dance alive across a copy while applying
        ``kwargs`` to the REAL inner LM (so per-call config still lands on the
        provider).
        """

        return hooked_lm_cls()(self._inner.copy(**kwargs), route_resolver=self._route_resolver)

    def forward(self, prompt: Any = None, messages: Any = None, **kwargs: Any) -> Any:
        """Delegate ``forward`` to the inner LM (defensive; hot path is ``__call__``)."""

        return self._inner.forward(prompt=prompt, messages=messages, **kwargs)

    async def aforward(self, prompt: Any = None, messages: Any = None, **kwargs: Any) -> Any:
        """Delegate ``aforward`` to the inner LM (defensive)."""

        return await self._inner.aforward(prompt=prompt, messages=messages, **kwargs)

    # ----------------------------------------------------------------- #
    # The per-request hook dance.                                        #
    # ----------------------------------------------------------------- #
    def __call__(self, prompt: Any = None, messages: Any = None, **kwargs: Any) -> Any:
        # Per-wrapper invocation state. Each agent forward builds its own
        # wrapper, so concurrent sessions cannot overwrite one another. Clear it
        # before hooks: a request that was answered, refused or not routed must
        # never reuse a prior real target.
        self._last_effective_lm = None
        call = _Call(self._inner, prompt, messages, kwargs)
        target = self._before(call)
        if target is not None:
            self._last_effective_lm = target
            call.reply = target(**call.arguments(target))
        return call.finish()

    async def acall(self, prompt: Any = None, messages: Any = None, **kwargs: Any) -> Any:
        self._last_effective_lm = None
        call = _Call(self._inner, prompt, messages, kwargs)
        target = self._before(call)
        if target is not None:
            self._last_effective_lm = target
            call.reply = await target.acall(**call.arguments(target))
        return call.finish()

    def _before(self, call: _Call) -> Any:
        """Fire ``before_model``: the model to ask, or ``None`` when a hook answered."""

        outcome = engine.fire(On.before_model, call.event)
        if outcome.stopped:
            from clio_agent.errors import CancellationError  # noqa: PLC0415

            raise CancellationError("the turn was stopped while a hook looked at its request")
        if outcome.denied is not None:
            record_hook_reason("hook_model_denied", deny_reason=outcome.denied.reason)
            raise HookDeniedModelCall(outcome.denied.reason)
        call.take(outcome)
        if outcome.answered is not None:
            _show_hook("model_answered")
            return None
        routes = [t.action.model for t in outcome.taken if isinstance(t.action, Route)]
        if not routes:
            return self._inner
        routed = self._resolve_route(routes[-1])
        if routed is None:
            record_hook_reason(HookFailure.hook_route_unavailable, model=routes[-1])
            return self._inner
        _show_hook("model_routed", model=routes[-1])
        return routed

    def _resolve_route(self, name: str) -> Any:
        """The model a hook named, by the per-instance or the global resolver."""

        resolver = self._route_resolver or _ROUTE_RESOLVER
        return None if resolver is None else resolver(name)


class _Call:
    """One request in either form, from the hooks before it to those after its reply."""

    def __init__(self, inner: Any, prompt: Any, messages: Any, kwargs: Mapping[str, Any]) -> None:
        self.typed = _is_typed(prompt)
        self.prompt, self.kwargs = prompt, dict(kwargs)
        self.messages = messages
        self.reply: Any = None
        self.synthetic = False
        self.event = _typed_event(inner, prompt) if self.typed else self._plain_event(inner)
        #: The event as the hooks left it.
        self.after = self.event

    def _plain_event(self, inner: Any) -> BeforeModelEvent:
        """The event of an adapter's request, without its credentials."""

        given = self.messages if self.messages is not None else self._prompt_messages()
        params = {
            key: value
            for key, value in self.kwargs.items()
            if key != "tools" and not key.startswith("api_")
        }
        return BeforeModelEvent(
            **_where(),
            view=view_of(given, tools=self.kwargs.get("tools") or ()),
            model=str(getattr(inner, "model", "") or ""),
            params=params,
        )

    def _prompt_messages(self) -> list[dict[str, Any]]:
        return [{"role": "user", "content": self.prompt or ""}]

    def take(self, outcome: HookOutcome) -> None:
        """Take what the hooks before the request made of it."""

        assert isinstance(outcome.event, BeforeModelEvent)
        self.after = outcome.event
        if outcome.answered is not None:
            answer = outcome.answered.value
            self.synthetic = True
            if self.typed:
                text = answer if isinstance(answer, str) else str(answer)
                self.reply = _typed_response(self.prompt, text)
            else:
                self.reply = _coerce_outputs(answer)
        elif self.after != self.event:
            _show_hook("model_changed", change=self._told())

    def _told(self) -> dict[str, Any]:
        """The change, for the note the person and the agent read."""

        told: dict[str, Any] = {}
        if self.after.view != self.event.view:
            # The messages that are not as they were; one that was left out is not among them.
            old = self.event.view.messages
            told["messages"] = [
                {"role": str(m.role), "content": m.text}
                for m in self.after.view.messages
                if m not in old
            ]
        if params := _changed_params(self.event, self.after):
            told["params"] = params
        return told

    def arguments(self, target: Any) -> dict[str, Any]:
        """What ``target`` is called with."""

        if self.typed:
            request = _patched_request(self.prompt, self.event, self.after)
            # A routed LM is called with its own model string (lm15 requires it).
            request = _with_model(request, str(getattr(target, "model", "") or request.model))
            return {"prompt": request, **self.kwargs}
        kwargs = {**self.kwargs, **_changed_params(self.event, self.after)}
        prompt, messages = self.prompt, self.messages
        if self.after.view != self.event.view:
            given = messages if messages is not None else self._prompt_messages()
            prompt, messages = (
                None,
                rebuilt(
                    given,
                    self.event.view,
                    self.after.view,
                    lambda role, text: {"role": role, "content": text},
                ),
            )
        return {"prompt": prompt, "messages": messages, **kwargs}

    def finish(self) -> Any:
        """Fire ``after_model`` on the reply; the reply as the hooks left it."""

        before = _response_text(self.reply) if self.typed else _outputs_text(self.reply)
        outcome = engine.fire(
            On.after_model,
            AfterModelEvent(
                session_id=self.event.session_id,
                turn_id=self.event.turn_id,
                cwd=self.event.cwd,
                text=before,
                calls=_reply_calls(self.reply) if self.typed else (),
                model=self.event.model,
                synthetic=self.synthetic,
                view=self.after.view,
                params=self.after.params,
            ),
            lacks=_AFTER_LACKS,
        )
        if outcome.stopped:
            return self.reply
        assert isinstance(outcome.event, AfterModelEvent)
        after = outcome.event
        if after.text == before:
            return self.reply
        _show_hook("reply_replaced")
        if not self.typed:
            return _coerce_outputs(after.text)
        reply = _rewritten(self.reply, after.text)
        # A check that failed closed withholds the reply's calls with its text.
        return reply if after.calls or not self._had_calls() else _without_calls(reply)

    def _had_calls(self) -> bool:
        return bool(_reply_calls(self.reply))


def _outputs_text(outputs: Any) -> str:
    """The text of an adapter's reply."""

    first = outputs[0] if isinstance(outputs, (list, tuple)) and outputs else outputs
    if isinstance(first, Mapping):
        return str(first.get("text") or first.get("content") or "")
    return "" if first is None else str(first)


def _reply_calls(response: Any) -> tuple[ToolCallPart, ...]:
    return tuple(
        ToolCallPart(part.id, part.id, part.name, dict(part.input))
        for part in response.message.parts
        if getattr(part, "type", "") == "tool_call"
    )


def _without_calls(response: Any) -> Any:
    import dataclasses  # noqa: PLC0415

    kept = tuple(p for p in response.message.parts if getattr(p, "type", "") != "tool_call")
    message = dataclasses.replace(response.message, parts=kept)
    return dataclasses.replace(response, message=message, finish_reason="stop")


def _hooked_lm_mixin() -> type:
    """Return the behaviour mixin — the per-request hook dance, no base LM.

    The mixin is a module-level class (:class:`_HookedLMBehaviour`); this
    function just names the seam :func:`hooked_lm_cls` calls to fetch it,
    preserving the lazy-build entry point without needing a class body defined
    per call.
    """

    return _HookedLMBehaviour


def hooked_lm_cls() -> Any:
    """Build (once) the concrete ``HookedLM`` = behaviour mixin + ``dspy.BaseLM``.

    The mixin precedes ``dspy.BaseLM`` in the MRO so its ``__call__``/``acall``/
    capability properties win, while ``isinstance(lm, dspy.BaseLM)`` still holds.
    """

    global _HOOKED_LM_CLS  # noqa: PLW0603
    if _HOOKED_LM_CLS is not None:
        return _HOOKED_LM_CLS
    dspy = _dspy()
    mixin = _hooked_lm_mixin()
    _HOOKED_LM_CLS = type("HookedLM", (mixin, dspy.BaseLM), {"forward_contract": "legacy"})
    return _HOOKED_LM_CLS


def build_hooked_lm(inner: Any, *, route_resolver: RouteResolver | None = None) -> Any:
    """Construct a ``HookedLM`` over ``inner`` unconditionally (tests / explicit wiring)."""

    return hooked_lm_cls()(inner, route_resolver=route_resolver)


def create_hooked_lm(config: Any, *, route_resolver: RouteResolver | None = None) -> Any:
    """Build a provider LM and wrap it for BeforeModel/AfterModel in one call (P2.4).

    A drop-in for ``create_lm`` at the ``dspy.context(lm=...)`` sites: constructs the
    real LM through the ``clio_agent.config.create_lm`` seam (so the test monkeypatch
    point is honoured) and applies :func:`wrap_lm_with_hooks` — which is pure
    pass-through (returns the inner LM unchanged) when no model hook is configured.
    """

    from clio_agent.config import create_lm  # noqa: PLC0415 - honour the monkeypatch seam

    return wrap_lm_with_hooks(create_lm(config), route_resolver=route_resolver)


def wrap_lm_with_hooks(lm: Any, *, route_resolver: RouteResolver | None = None) -> Any:
    """Wrap ``lm`` in a ``HookedLM`` iff a model hook is configured (P2.4).

    The pass-through fast path: when no ``BeforeModel``/``AfterModel`` hook exists the
    inner LM is returned UNCHANGED — the wrapper is never constructed, so a turn with
    no model hook pays zero overhead and produces identical output. Call it at every
    ``dspy.context(lm=...)`` site around the forward path.
    """

    dispatcher = engine.installed()
    sid = _resolve_call_context()[0]
    if dispatcher is None or not any(
        dispatcher.runs_on(point, sid) for point in (On.before_model, On.after_model)
    ):
        return lm
    return build_hooked_lm(lm, route_resolver=route_resolver)


def _resolve_call_context() -> tuple[str, str, str]:
    """Best-effort (session_id, turn_id, cwd) for the model envelope.

    Resolved from the GACT turn contextvars (the same seam ``call_trace`` reads),
    so no plumbing has to thread session identity through every ``dspy.context``
    site. Absent a live turn (CLI/optimizer) all three are empty — the hook still
    fires with the model request, just without session provenance.
    """

    try:
        from clio_agent.gact.context import (  # noqa: PLC0415
            active_session_id,
            active_turn_id,
        )
    except Exception:  # noqa: BLE001 - app layer unavailable (CLI/optimizer path)
        return "", "", ""
    try:
        return active_session_id() or "", active_turn_id() or "", ""
    except Exception:  # noqa: BLE001 - never let context resolution break a call
        return "", "", ""
