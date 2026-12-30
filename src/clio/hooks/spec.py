"""The ``hook`` decorator, the :class:`HookSpec` it makes, and the actions as ``hook.<name>``."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from clio.hooks import actions
from clio.hooks.events import HookEvent
from clio.hooks.points import HOOK_EVENTS, On
from clio.hooks.words import ChangeField, Power, Shows, Unattended
from clio.names import named


@dataclass(frozen=True)
class HookSpec:
    """A hook declared with :func:`hook`."""

    event: On
    function: Callable[..., Any]
    id: str = ""
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    tools: str = ""
    #: ``None``: not said, which is ``False`` for a plugin's hook (see :mod:`clio.hooks`).
    fail_closed: bool | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    #: The behavior's name in the interface.
    title: str = ""
    #: What it may do. ``None``: not said, which is what hooks could do before ``may`` existed.
    may: tuple[Power, ...] | None = None
    #: The most seconds one run may take; ``None``: no limit.
    timeout: float | None = None
    #: The purposes of a request it runs for; empty: every one for a hook that may change the
    #: request, and the agent's own work for any other.
    purposes: tuple[str, ...] = ()
    #: How a reply is shown until the hook has run; ``None``: it is held back.
    shows: Shows | None = None

    def __call__(self, ev: HookEvent) -> Any:
        return self.function(ev)

    @property
    def description(self) -> str:
        """What the author says it does: the first paragraph of its docstring."""

        return " ".join((self.function.__doc__ or "").strip().split("\n\n")[0].split())


def _tool_pattern(tools: Any) -> str:
    """``tools`` as the regular expression over tool names that the loader reads."""

    if not tools:
        return ""
    if isinstance(tools, str):
        return tools
    items = tools if isinstance(tools, Iterable) else (tools,)
    names = [str(getattr(item, "name", None) or getattr(item, "__name__", "")) for item in items]
    if not all(names):
        raise TypeError(
            "tools takes the tools a hook is for, such as [shell.tools.shell_bash], "
            f"or a regular expression over their names; got {tools!r}"
        )
    return "(?:" + "|".join(re.escape(name) for name in names) + ")"


def _powers(value: Power | Iterable[Power]) -> tuple[Power, ...]:
    """One power or several, as a tuple."""

    return (value,) if isinstance(value, str) else tuple(value)


def _names(value: str | Iterable[str] | None) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(item) for item in value)


def _limit(timeout: float | None) -> float | None:
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) or not 0 < timeout < 1e9:
        raise ValueError(f"hook: timeout must be a number of seconds above 0, not {timeout!r}")
    return float(timeout)


#: The fields of ``hook.change`` that list names, and where an object keeps its own.
_LISTS = {"tools": "name", "calls": "call_id", "keep": "id"}


class _HookDecorator:
    """``hook``: the decorator, and what a hook may return."""

    def __call__(
        self,
        event: On,
        *,
        id: str = "",  # noqa: A002 - the design's public field name
        before: str | list[str] | tuple[str, ...] | None = None,
        after: str | list[str] | tuple[str, ...] | None = None,
        tools: Any = "",
        fail_closed: bool | None = None,
        title: str = "",
        may: Power | Iterable[Power] | None = None,
        timeout: float | None = None,
        purposes: str | Iterable[str] | None = None,
        shows: Shows | None = None,
    ) -> Callable[[Callable[..., Any]], HookSpec]:
        """Declare a hook on ``event``, a name of :class:`On`: ``@hook(On.tool_call)``.

        ``title`` names the behavior where a person sees it. ``may`` lists what the hook may
        do, as names (``may=[Power.ask]``); anything else it returns is refused. A hook
        that says nothing may do what hooks could before ``may`` existed: refuse, add text,
        and change a tool's result or the final answer.

        ``tools`` narrows a tool event to some tools: the tools themselves
        (``tools=[shell.tools.shell_bash]``), or an anchored regular expression over
        their names. ``purposes`` narrows a model event to some requests
        (:class:`~clio.hooks.words.Purpose`, or the name of a plugin's role). ``timeout`` is
        the most seconds one run may take. ``shows`` says how a reply is shown until an
        ``after_model`` hook has run (:class:`~clio.hooks.words.Shows`).

        ``fail_closed`` makes an exception inside a hook stop what it was asked about
        instead of letting it through (see :mod:`clio.hooks`).

        A plugin written before the names existed gives the event as text, which still
        loads.
        """

        if event not in HOOK_EVENTS:
            known = ", ".join(f"On.{name}" for name in sorted(HOOK_EVENTS))
            raise ValueError(f"unknown hook event {event!r}; expected one of: {known}")
        event = On(event)
        tools = _tool_pattern(tools)
        powers = (
            None if may is None else tuple(named("hook: may", word, Power) for word in _powers(may))
        )
        shown = None if shows is None else named("hook: shows", shows, Shows)
        if shown is Shows.live and fail_closed:
            raise ValueError(
                "hook: a hook with fail_closed=True holds the reply back, so shows must be "
                "Shows.after"
            )
        limit = _limit(timeout)

        def wrap(function: Callable[..., Any]) -> HookSpec:
            return HookSpec(
                event=event,
                function=function,
                id=id or function.__name__,
                before=_names(before),
                after=_names(after),
                tools=tools,
                fail_closed=fail_closed,
                title=title,
                may=powers,
                timeout=limit,
                purposes=_names(purposes),
                shows=shown,
            )

        return wrap

    @staticmethod
    def allow(context: str = "") -> actions.Allow | actions.Add:
        """Let it go on; ``context`` is added to what the agent reads."""

        return actions.Add(context) if context else actions.Allow()

    @staticmethod
    def deny(reason: str) -> actions.Deny:
        """Refuse it. The agent reads ``reason``; for ``stop`` it goes back to work on it."""

        return actions.Deny(reason)

    @staticmethod
    def replace(output: Any, reason: str = "") -> actions.Change:
        """Give ``output`` in place of a tool's result, or of the final answer."""

        return actions.Change({ChangeField.result: output}, reason=reason)

    @staticmethod
    def ask(
        question: str,
        options: Iterable[str] = (),
        *,
        approves: str | Iterable[str] = (),
        always: bool = False,
        unattended: Unattended = Unattended.allow,
    ) -> actions.Ask:
        """Ask the person first. Without ``options`` the answers are Yes and No.

        ``approves`` names the options that mean yes. ``always`` asks in the approval mode
        that approves everything too. ``unattended=Unattended.deny`` refuses where nobody can be
        reached, as in a script's run; without it the run's setting answers there.
        """

        return actions.Ask(
            question=question,
            options=_names(options),
            approves=_names(approves),
            always=always,
            unattended=named("hook.ask: unattended", unattended, Unattended),
        )

    @staticmethod
    def change(**fields: Any) -> actions.Change:
        """Replace what the event carries, by name (:class:`~clio.hooks.words.ChangeField`).

        ``arguments`` of a tool call; ``text`` of a message, a command's prompt or a reply;
        ``result`` and ``failed`` of a tool call; ``view`` and ``params`` of a request; the
        ``calls`` of a reply that stay, by their ids; a subagent's ``task``; the ``tools`` a
        turn has; ``focus``, ``keep`` and ``summary`` of a compaction.
        """

        for name, attribute in _LISTS.items():
            if name in fields:
                given = fields[name]
                items = (given,) if isinstance(given, str) else tuple(given)
                fields[name] = tuple(str(getattr(item, attribute, item)) for item in items)
        return actions.change(fields)

    @staticmethod
    def answer(value: Any) -> actions.StandIn:
        """Answer in place of the tool, of the model, or of the whole turn."""

        return actions.StandIn(value)

    @staticmethod
    def add(text: str, *, section: str = "") -> actions.Add:
        """Give the agent ``text`` to read, with the plugin's name.

        On ``turn_start``, ``section`` makes it a section of the prompt under that heading.
        """

        return actions.Add(text, section=section)

    @staticmethod
    def route(model: Any) -> actions.Route:
        """Send this request to another model: ``provider/model``, or a model of ``clio``."""

        return actions.Route(model if isinstance(model, str) else f"{model.id}/{model.model}")

    @staticmethod
    def again(reason: str = "") -> actions.Again:
        """Repeat the request, with ``reason`` for the model to read."""

        return actions.Again(reason)

    @staticmethod
    def compact(focus: str = "") -> actions.Compact:
        """Compact the conversation before the next request."""

        return actions.Compact(focus)

    @staticmethod
    def finish(reason: str) -> actions.Finish:
        """End the turn after this step. The person reads ``reason``."""

        return actions.Finish(reason)

    @staticmethod
    def follow_up(text: str) -> actions.FollowUp:
        """Start another turn with ``text``, after this one has settled."""

        return actions.FollowUp(text)

    @staticmethod
    def note(text: str) -> actions.Note:
        """Show a line under the final answer."""

        return actions.Note(text)

    @staticmethod
    def check(passed: bool, text: str = "") -> actions.Check:
        """Show a passed or failed check under the final answer."""

        return actions.Check(bool(passed), text)

    @staticmethod
    def revise(text: str, reason: str = "") -> actions.Revise:
        """Give a new final answer. The first one stays readable, with ``reason``."""

        return actions.Revise(text, reason)


hook = _HookDecorator()
