"""The points of a request to a model: ``before_model``, ``after_model``, ``model_failed``.

Every request goes through here, whoever makes it: a step of the agent, the summary of a
compaction, a judge, a title. :func:`with_points` gives a model whose calls fire the points,
as a view over the model's own connections, and each request asks which hooks are due. With
none, the call goes to the model as it came.

Two forms of a request exist: the agent loop's typed ``Request``, and the messages a module of
the engine sends. :mod:`clio_agent.hooks._requests` shows either as a view and makes a hook's
changes on it.

Hooks run off the event loop that carries the model connections, so one that takes its time
holds up no other conversation.
"""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Awaitable, Callable, Generator, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from clio.hooks import HOOK_EVENTS, On
from clio.hooks.actions import Again, Route
from clio.hooks.events import AfterModelEvent, BeforeModelEvent, HookEvent, ModelFailedEvent
from clio.hooks.words import HookMode, Power, Purpose, Shows
from clio_agent.errors import ClioError
from clio_agent.hooks import HookFailure, engine
from clio_agent.hooks._hook import Hook
from clio_agent.hooks._mode import modes_of
from clio_agent.hooks._outcome import Taken
from clio_agent.hooks._points import POINTS
from clio_agent.hooks._reasons import record_hook_reason
from clio_agent.hooks._requests import rebuilt, view_of
from clio_agent.lm.model_forms import (
    changes_last_reply,
    config_params,
    read_outputs,
    read_response,
    restart_kept_conversation,
    stand_in,
    with_params,
    with_reply,
    with_view,
    withheld,
)
from clio_agent.lm.model_notes import keep_notes, split_notes, with_notes
from clio_agent.lm.model_routes import (
    Routed,
    Shared,
    for_target,
    model_ref,
    note_answered,
    previous_model,
    route_of,
)
from clio_agent.lm.model_said import (
    marked,
    name_of,
    names_of,
    notice,
    raise_if_stopped,
    show,
    what_changed,
    where,
    who,
)

_EVENTS = tuple(HOOK_EVENTS[on] for on in (On.before_model, On.after_model, On.model_failed))

#: How often hooks may have one request sent again, for a reply they refuse and for a failure
#: together. Past it the reply counts, or the failure stands, with a typed reason.
REPEATS = 5


class HookDeniedModelCall(ClioError):
    """A hook refused a request to a model, so it was not sent. No fault of the model's.

    The turn ends with it: the message has the hook's reason, and the details name the hook.
    """

    def __init__(self, reason: str, *, by: Taken | None = None, model: str = "") -> None:
        who = (by.title or by.plugin or by.hook) if by is not None else ""
        said = reason or "it gave no reason"
        super().__init__(
            f"{who or 'A behavior'} stopped this request to the model: {said}",
            error_type="hook_model_denied",
            details={
                "hook": by.hook if by is not None else "",
                "plugin": by.plugin if by is not None else "",
                "title": by.title if by is not None else "",
                "hook_reason": reason,
                "model": model,
            },
        )


class AskAgain(Exception):
    """A hook wants another reply. The caller that streams the request sends it again."""

    def __init__(self, by: str, reason: str) -> None:
        super().__init__(f"{by} asked for another reply")
        self.by = by
        self.reason = reason


@dataclass
class Asking:
    """One request until it has its reply, over every time it is sent.

    The agent loop streams its replies, so it repeats a request itself: :func:`streaming`
    makes this for it. For every other caller the model does.
    """

    lm: Any
    #: How often hooks had it sent again.
    repeats: int = 0
    #: What hooks said the model should know of a reply they refused, or of a failure.
    reasons: list[str] = field(default_factory=list)
    #: The model a hook chose after a failure.
    route: Routed | None = None
    #: The model that was asked last, where hooks had a say in that.
    target: Any = None
    #: A hook gave the last reply, and no model was asked.
    stood_in: bool = False
    #: The hooks that changed the last reply, by the name a person knows.
    changed_by: tuple[str, ...] = ()
    #: The same behaviors as the transcript names them.
    changers: tuple[dict[str, str], ...] = ()
    #: Makes the reply of what was streamed, before hooks see it.
    amend: Callable[[Any], Awaitable[Any]] | None = None

    def may_repeat(self, event: str) -> bool:
        """Whether hooks may have it sent once more. The limit is recorded when it is met."""

        if self.repeats >= REPEATS:
            record_hook_reason(
                HookFailure.hook_action_unsupported,
                event=event,
                error=f"hooks had this request sent again {REPEATS} times; that is the most",
            )
            return False
        self.repeats += 1
        return True

    def with_reasons(self, request: Any) -> Any:
        """The typed ``request`` with what hooks said at its end."""

        if not self.reasons:
            return request
        from dspy.lm15 import Message  # noqa: PLC0415

        said = tuple(Message.developer(marked(reason)) for reason in self.reasons)
        return dataclasses.replace(request, messages=(*request.messages, *said))


_ASKING: ContextVar[Asking | None] = ContextVar("clio_model_asking", default=None)


@contextmanager
def streaming(lm: Any) -> Iterator[Asking]:
    """The caller shows the replies of ``lm`` as they come, and repeats a request itself.

    Inside, a reply a hook refuses raises :class:`AskAgain`, and a failure is raised as it is:
    the caller asks :func:`after_failure` once its own recovery is over.
    """

    asking = Asking(lm)
    token = _ASKING.set(asking)
    try:
        yield asking
    finally:
        _ASKING.reset(token)


def asking_of(lm: Any) -> Asking | None:
    """The request the caller of ``lm`` streams now, if it streams one of this very model."""

    asking = _ASKING.get()
    return asking if asking is not None and asking.lm is lm else None


# --------------------------------------------------------------------------- #
# a model whose calls fire the points
# --------------------------------------------------------------------------- #


class _Points:
    """The part of a model's class that fires the points around its calls."""

    _clio_purpose: str = Purpose.agent
    _clio_shared: Shared

    def __call__(self, prompt: Any = None, **kwargs: Any) -> Any:
        ask = super().__call__  # type: ignore[misc]
        if not _due():
            return ask(prompt, **kwargs)
        steps = _exchange(_Call(self, prompt, kwargs))
        turn = _advance(steps)
        while not isinstance(turn, _Done):
            asked = ask if turn.target is self else turn.target
            try:
                reply = asked(turn.prompt, **turn.kwargs)
            except Exception as failed:  # noqa: BLE001 - handed to the exchange, which raises it
                turn = _advance(steps, failed=failed)
            else:
                turn = _advance(steps, reply=reply)
        return turn.reply

    async def acall(self, prompt: Any = None, **kwargs: Any) -> Any:
        ask = super().acall  # type: ignore[misc]
        if not _due():
            return await ask(prompt, **kwargs)
        steps = _exchange(_Call(self, prompt, kwargs))
        turn = await _off_loop(partial(_advance, steps))
        while not isinstance(turn, _Done):
            asked = ask if turn.target is self else turn.target.acall
            try:
                reply = await asked(turn.prompt, **turn.kwargs)
                if turn.amend is not None:
                    reply = await turn.amend(reply)
            except Exception as failed:  # noqa: BLE001 - handed to the exchange, which raises it
                turn = await _off_loop(partial(_advance, steps, failed=failed))
            else:
                turn = await _off_loop(partial(_advance, steps, reply=reply))
        return turn.reply


_POINTED: dict[type, type] = {}


def with_points(lm: Any, purpose: str = "") -> Any:
    """``lm`` as a model whose requests fire the points, each saying it is for ``purpose``.

    The view shares the connections of ``lm`` and has its own history, as ``lm.copy()`` does.
    Without ``purpose`` it keeps the one it has, or is for the agent's own work.
    """

    if isinstance(lm, _Points):
        if not purpose or purpose == lm._clio_purpose:
            return lm
        view: Any = _copy(lm)
    else:
        view = _copy(lm)
        kind = type(lm)
        if kind not in _POINTED:
            _POINTED[kind] = type(kind.__name__, (_Points, kind), {"__module__": __name__})
        view.__class__ = _POINTED[kind]
        view._clio_shared = Shared()
    view._clio_purpose = str(purpose or Purpose.agent)
    return view


def create_model(config: Any, purpose: str = "") -> Any:
    """The model of a provider's ``config``, with the points."""

    from clio_agent.config import create_lm  # noqa: PLC0415 - the seam tests replace

    return with_points(create_lm(config), purpose)


def _copy(lm: Any) -> Any:
    made = getattr(lm, "copy", None)
    return made() if callable(made) else copy.copy(lm)


async def _off_loop(work: Callable[[], Any]) -> Any:
    """Run a step with its hooks on a thread; when the turn stops, do not wait for it."""

    from anyio.to_thread import run_sync  # noqa: PLC0415

    return await run_sync(work, abandon_on_cancel=True)


def _due() -> bool:
    """Whether any hook of this conversation is on a point of a request."""

    dispatcher = engine.installed()
    if dispatcher is None:
        return False
    sid = where()["session_id"]
    here = [h for h in dispatcher.hooks_of(sid) if any(h.runs_on(event) for event in _EVENTS)]
    if not here:  # without reading the modes, which costs more than all of the rest
        return False
    modes = modes_of(sid)
    return any(h.administrators or modes.of(h) is not HookMode.off for h in here)


# --------------------------------------------------------------------------- #
# one request
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class _Ask:
    """What to ask which model."""

    target: Any
    prompt: Any
    kwargs: dict[str, Any]
    amend: Callable[[Any], Awaitable[Any]] | None = None


@dataclass(frozen=True)
class _Done:
    reply: Any


def _advance(
    steps: Generator[_Ask, Any, Any], *, reply: Any = None, failed: Exception | None = None
) -> _Ask | _Done:
    """Take the exchange to its next request, or to its reply."""

    try:
        return steps.throw(failed) if failed is not None else steps.send(reply)
    except StopIteration as end:
        return _Done(end.value)


def _exchange(call: _Call) -> Generator[_Ask, Any, Any]:
    """The request with its hooks, until there is a reply that counts."""

    while True:
        target = call.before()
        if target is not None:
            try:
                call.reply = yield call.request_to(target)
            except Exception as failed:
                if call.streamed or not after_failure(call.asking, failed):
                    raise
                continue
        if call.after():
            return call.reply


class _Call:
    """One request in either form, from the hooks before it to those after its reply."""

    def __init__(self, lm: Any, prompt: Any, kwargs: Mapping[str, Any]) -> None:
        self.typed = all(hasattr(prompt, name) for name in ("messages", "config", "model"))
        self.lm, self.prompt, self.kwargs = lm, prompt, dict(kwargs)
        self.messages = self.kwargs.pop("messages", None)
        streamed = asking_of(lm)
        self.streamed = streamed is not None
        self.asking = streamed or Asking(lm)
        self.reply: Any = None
        #: Notes of earlier requests with their places, and the messages that are new ones.
        self.kept: list[tuple[int, Any]] = []
        self.new: list[Any] = []

    # -- before ------------------------------------------------------------- #

    def before(self) -> Any:
        """Fire ``before_model``: the model to ask, or ``None`` when a hook answered."""

        asking = self.asking
        asking.target, asking.stood_in = None, False
        asking.changed_by, asking.changers = (), ()
        self.request, self.rows = self.prompt, self.messages
        self.kept, self.new = [], []
        if self.typed:
            self.request, self.kept = split_notes(self.request)
        if not self.streamed:  # a caller that repeats the request itself has put them in
            self._add_reasons()
        shared = self.lm._clio_shared
        shared.previous = shared.previous or previous_model()
        self.event = self._event(shared.previous)
        self.routed: tuple[Taken, Routed | None] | None = None
        outcome = engine.fire(On.before_model, self.event, routed=self._with_route)
        raise_if_stopped(outcome)
        assert isinstance(outcome.event, BeforeModelEvent)
        self.changed = outcome.event
        if outcome.denied is not None:
            record_hook_reason("hook_model_denied", deny_reason=outcome.denied.reason)
            raise HookDeniedModelCall(
                outcome.denied.reason, by=outcome.ended, model=self.changed.model
            )
        if outcome.answered is not None:
            self.reply = stand_in(outcome.answered.value, self.request if self.typed else None)
            asking.stood_in = True
            show("model_answered", who(outcome, "answer"))
            return None
        if (self.changed.view, self.changed.params) != (self.event.view, self.event.params):
            said = what_changed(self.event, self.changed, outcome)
            show("model_changed", who(outcome, "change"), change=said)
        routed = self._routed() or asking.route
        target = routed.lm if routed is not None else self.lm
        shared.previous = model_ref(target)
        asking.target = target
        return target

    def _add_reasons(self) -> None:
        if self.typed:
            self.request = self.asking.with_reasons(self.request)
        elif self.asking.reasons:
            given = self.rows if self.rows is not None else self._as_rows(self.request)
            said = [{"role": "user", "content": marked(r)} for r in self.asking.reasons]
            self.request, self.rows = None, [*given, *said]

    @staticmethod
    def _as_rows(prompt: Any) -> list[dict[str, Any]]:
        return [{"role": "user", "content": prompt or ""}]

    def _event(self, previous: str) -> BeforeModelEvent:
        if self.typed:
            from clio_agent.lm.call_trace import _system_text  # noqa: PLC0415

            request = self.request
            system = _system_text(request.system) if request.system else ""
            view = view_of(request.messages, system=system, tools=request.tools)
            params = config_params(request.config)
        else:
            rows = self.rows if self.rows is not None else self._as_rows(self.request)
            view = view_of(rows, tools=self.kwargs.get("tools") or ())
            params = {
                key: value
                for key, value in self.kwargs.items()
                if key != "tools" and not key.startswith("api_")
            }
        config = getattr(self.lm, "_clio_provider_config", None)
        return BeforeModelEvent(
            **where(),
            view=view,
            purpose=self.lm._clio_purpose,
            model=self._answers(None),
            previous_model=previous,
            effort=str(getattr(config, "thinking_level", "") or ""),
            params=params,
        )

    def _with_route(self, event: HookEvent, taken: Taken) -> HookEvent:
        """``event`` with the model that answers when ``taken`` routes the request.

        The hooks that judge the request see that model, which is the request's own when the
        other one cannot be used.
        """

        assert isinstance(event, BeforeModelEvent)
        self.routed = taken, route_of(self.lm, taken)
        return dataclasses.replace(event, model=self._answers(self.routed[1]))

    def _answers(self, routed: Routed | None) -> str:
        chosen = routed or self.asking.route
        return model_ref(chosen.lm if chosen is not None else self.lm)

    def _routed(self) -> Routed | None:
        """The model the hooks chose, when it is another one that the person can use."""

        if self.routed is None:
            return None
        taken, routed = self.routed
        if routed is not None and routed.lm is not self.lm:
            show("model_routed", [taken.name], model=routed.ref)
        return routed

    def request_to(self, target: Any) -> _Ask:
        """What ``target`` is asked, with everything the hooks changed."""

        before, after = self.event, self.changed
        params = {k: v for k, v in after.params.items() if before.params.get(k, _NONE) != v}
        if before.view != after.view and changes_last_reply(before.view, after.view):
            restart_kept_conversation()
        if self.typed:
            added: list[Any] = []
            request = with_view(self.request, before.view, after.view, added)
            if getattr(target, "_clio_append_only", False):
                said = len(self.asking.reasons)  # they are the last of the request
                self.new = [*(self.request.messages[-said:] if said else ()), *added]
                request = with_notes(request, self.kept, self.new)
            if target is not self.lm:
                request = for_target(request, self.lm, target)
            asked = with_params(request, params)
            return _Ask(target, asked, self.kwargs, self.asking.amend)
        prompt, rows = self.request, self.rows
        if after.view != before.view:
            given = rows if rows is not None else self._as_rows(prompt)
            rows = rebuilt(
                given,
                before.view,
                after.view,
                lambda role, text: {"role": role, "content": text},
            )
            prompt = None
        form = {} if rows is None else {"messages": rows}
        return _Ask(target, prompt, {**form, **self.kwargs, **params})

    # -- after -------------------------------------------------------------- #

    def after(self) -> bool:
        """Fire ``after_model``. ``False``: the request is to be sent again."""

        asking = self.asking
        thinking, text, calls = (
            read_response(self.reply) if self.typed else read_outputs(self.reply)
        )
        given = AfterModelEvent(
            session_id=self.event.session_id,
            turn_id=self.event.turn_id,
            cwd=self.event.cwd,
            text=text,
            thinking=thinking,
            calls=calls,
            purpose=self.event.purpose,
            model=model_ref(asking.target) if asking.target is not None else self.event.model,
            synthetic=asking.stood_in,
            view=self.changed.view,
            params=self.changed.params,
        )
        if asking.target is not None and self.event.purpose == Purpose.agent:
            note_answered(self.reply, asking.target)
        outcome = engine.fire(On.after_model, given)
        raise_if_stopped(outcome)
        again = next((t for t in outcome.taken if isinstance(t.action, Again)), None)
        if again is not None and asking.may_repeat(HOOK_EVENTS[On.after_model]):
            assert isinstance(again.action, Again)
            return self._send_again(name_of(again), again.action.reason)
        assert isinstance(outcome.event, AfterModelEvent)
        if self.event.purpose == Purpose.agent:
            keep_notes(asking.target, self.new)
        after = outcome.event
        if after.text == text and after.calls == calls:
            return True
        asking.changed_by = names_of(outcome, "change")
        asking.changers = tuple(who(outcome, "change"))
        if self.typed:
            self.reply = with_reply(self.reply, given, after, drop_thoughts=withheld(outcome))
            restart_kept_conversation()  # the provider has the reply as it wrote it
        else:
            self.reply = [after.text]
        if not self.streamed:  # else the one that shows the reply says so
            show("reply_replaced", who(outcome, "change"))
        return True

    def _send_again(self, by: str, reason: str) -> bool:
        if reason:
            self.asking.reasons.append(reason)
        said = f"{by} asked the model for another reply" + (f": {reason}" if reason else ".")
        notice("hook_model_again", said, by=[by], reason=reason)
        if self.streamed:
            raise AskAgain(by, reason)
        return False


def after_failure(asking: Asking, failed: BaseException) -> bool:
    """Fire ``model_failed`` for a request that got no reply. ``True``: send it again.

    The failure is always said: in a notice when a hook has the request sent again, else by the
    error itself, which stands.
    """

    from clio_agent.gact.runtime.globals import _TurnCancelled  # noqa: PLC0415

    refused = isinstance(failed, ClioError) and failed.error_type in _NO_FAILURE
    if refused or isinstance(failed, _TurnCancelled) or not isinstance(failed, Exception):
        return False
    lm = asking.lm
    model = model_ref(asking.target if asking.target is not None else lm)
    outcome = engine.fire(
        On.model_failed,
        ModelFailedEvent(
            **where(),
            purpose=getattr(lm, "_clio_purpose", Purpose.agent),
            model=model,
            reason=_code(failed),
            message=str(failed),
            attempts=asking.repeats,
        ),
    )
    raise_if_stopped(outcome)
    again = next((t for t in outcome.taken if isinstance(t.action, Again)), None)
    route = next((t for t in outcome.taken if isinstance(t.action, Route)), None)
    routed = route_of(lm, route) if route is not None else None
    if again is None and routed is None:
        return False
    if not asking.may_repeat(HOOK_EVENTS[On.model_failed]):
        return False
    if again is not None and isinstance(again.action, Again) and again.action.reason:
        asking.reasons.append(again.action.reason)
    chosen = f"sent to {routed.ref}" if routed is not None else "sent again"
    asking.route = routed or asking.route
    by = name_of(route if routed is not None and route is not None else again)
    notice(
        "hook_model_failed",
        f"The request to {model} failed: {failed}\n{by} had it {chosen}.",
    )
    return True


#: Ends that are no failure of the model.
_NO_FAILURE = frozenset({"hook_model_denied", "cancelled"})
_NONE = object()


def _code(failed: Exception) -> str:
    """The code of a failure: the provider's own word for it where it has one."""

    for name in ("code", "error_type", "reason"):
        found = getattr(failed, name, None)
        if isinstance(found, str) and found:
            return found
    return type(failed).__name__


# --------------------------------------------------------------------------- #
# how a reply is shown while hooks may still change it
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ReplyHold:
    """The hooks that may change a reply: by them it is held back, or shown as it comes."""

    names: tuple[str, ...] = ()
    held: bool = False


def reply_hold(lm: Any) -> ReplyHold:
    """What the hooks on ``after_model`` mean for how a reply of ``lm`` is shown."""

    dispatcher = engine.installed()
    if dispatcher is None or not isinstance(lm, _Points):
        return ReplyHold()
    here = where()
    event = AfterModelEvent(**here, purpose=lm._clio_purpose, model=model_ref(lm))
    modes = modes_of(here["session_id"])

    def acts(hook: Hook) -> bool:
        return hook.administrators or modes.of(hook) is HookMode.on

    due = [h for h in dispatcher.hooks_of(here["session_id"]) if h.runs_for(event) and acts(h)]
    changing = [h for h in due if h.powers(POINTS[On.after_model]) & {Power.change, Power.again}]
    names = tuple(dict.fromkeys(h.title or h.plugin or h.id for h in changing))
    return ReplyHold(names, any(h.fail_closed or h.shows is not Shows.live for h in changing))


__all__ = [
    "REPEATS",
    "AskAgain",
    "Asking",
    "HookDeniedModelCall",
    "ReplyHold",
    "after_failure",
    "asking_of",
    "create_model",
    "reply_hold",
    "streaming",
    "with_points",
]
