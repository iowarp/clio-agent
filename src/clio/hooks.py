"""The ``hook`` decorator.

A plugin's ``ai.iowarp.clio/hooks/*.py`` declares hooks as decorated functions::

    @hook("tool_result", after="core.audit")
    def redact_paths(ev): ...

Every hook has an id, ``<plugin>.<function name>`` unless ``id=`` says
otherwise, so ``before=`` and ``after=`` can reference it. Resolution orders
hooks from child to parent (the plugins a subclass or a user delta adds run
before the ones its parent carried), applies ``before``/``after``, and rejects a
cycle.

A hook receives a :class:`HookEvent` and returns ``None`` to allow, ``hook.deny(reason)``,
``hook.allow(context)`` or the mapping they make (``decision``, ``reason``,
``additional_context``), or raises :class:`PermissionError` to deny with that message.
A ``tool_result`` hook may return ``hook.replace(text)``: what the agent reads instead of
the result.

``fail_closed`` says what an exception inside a hook that may refuse does: ``True`` refuses
the call, else it goes through. A script's own hook (``hooks = [...]`` on an ``Agent``
class) also has it decide what happens when the script is not running: ``True`` refuses,
and otherwise the hook is skipped.

An ``answer`` hook sees the turn's final answer in ``ev.answer`` and may return
``note`` (a line shown under the answer), ``check`` (``{"passed": bool, "text":
str}``) and ``answer`` (a replacement, shown as a revision with ``reason``)::

    @hook("answer")
    def cite_check(ev):
        if "http" not in (ev.answer or ""):
            return {"check": {"passed": False, "text": "No source is cited."}}
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class On(StrEnum):
    """The moments a hook can run at, for :func:`hook`: ``@hook(On.tool_call)``."""

    tool_call = "tool_call"
    tool_result = "tool_result"
    tool_batch = "tool_batch"
    prompt_submit = "prompt_submit"
    #: A typed command, before it reaches the model (``plugin:command`` in ``command_name``).
    prompt_expansion = "prompt_expansion"
    stop = "stop"
    answer = "answer"
    session_start = "session_start"
    session_end = "session_end"
    subagent_start = "subagent_start"
    subagent_stop = "subagent_stop"
    pre_compact = "pre_compact"
    before_model = "before_model"
    after_model = "after_model"


#: SDK event names and the CLIO hook events they fire on.
HOOK_EVENTS: dict[str, str] = {
    On.tool_call: "PreToolUse",
    On.tool_result: "PostToolUse",
    On.tool_batch: "PostToolBatch",
    On.prompt_submit: "UserPromptSubmit",
    On.prompt_expansion: "UserPromptExpansion",
    On.stop: "Stop",
    On.answer: "Answer",
    On.session_start: "SessionStart",
    On.session_end: "SessionEnd",
    On.subagent_start: "SubagentStart",
    On.subagent_stop: "SubagentStop",
    On.pre_compact: "PreCompact",
    On.before_model: "BeforeModel",
    On.after_model: "AfterModel",
}


@dataclass(frozen=True)
class HookEvent:
    """What a hook sees for one event."""

    event: str
    session_id: str = ""
    turn_id: str = ""
    cwd: str = ""
    tool_name: str | None = None
    tool_input: Mapping[str, Any] | None = None
    prompt: str | None = None
    payload: Mapping[str, Any] | None = None
    answer: str | None = None

    @property
    def tool(self) -> str:
        """The full name of the tool called, such as ``shell_bash``; empty for none."""

        return self.tool_name or ""

    @property
    def arguments(self) -> Mapping[str, Any]:
        """The arguments of the tool call."""

        return self.tool_input or {}

    @property
    def args(self) -> Mapping[str, Any]:
        """:attr:`arguments`, by its short name."""

        return self.arguments

    @property
    def result(self) -> Any:
        """What the tool returned, for a ``tool_result`` hook."""

        return (self.payload or {}).get("result")


@dataclass(frozen=True)
class HookSpec:
    """A hook declared with :func:`hook`."""

    event: On
    function: Callable[[HookEvent], Any]
    id: str = ""
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    tools: str = ""
    #: ``None``: not said, which is ``False`` for a plugin's hook (see the module docstring).
    fail_closed: bool | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __call__(self, ev: HookEvent) -> Any:
        return self.function(ev)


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


def _names(value: str | list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(item) for item in value)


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
    ) -> Callable[[Callable[..., Any]], HookSpec]:
        """Declare a hook on ``event``, a name of :class:`On`: ``@hook(On.tool_call)``.

        ``tools`` narrows a tool event to some tools: the tools themselves
        (``tools=[shell.tools.shell_bash]``), or an anchored regular expression over
        their names. ``fail_closed`` makes an exception inside a deny-capable hook deny
        the call instead of letting it through (see the module docstring).

        A plugin written before the names existed gives the event as text, which still
        loads.
        """

        if event not in HOOK_EVENTS:
            known = ", ".join(f"On.{name}" for name in sorted(HOOK_EVENTS))
            raise ValueError(f"unknown hook event {event!r}; expected one of: {known}")
        event = On(event)
        tools = _tool_pattern(tools)

        def wrap(function: Callable[..., Any]) -> HookSpec:
            return HookSpec(
                event=event,
                function=function,
                id=id or function.__name__,
                before=_names(before),
                after=_names(after),
                tools=tools,
                fail_closed=fail_closed,
            )

        return wrap

    @staticmethod
    def allow(context: str = "") -> dict[str, Any]:
        """Let it go on; ``context`` is added to what the agent reads."""

        return {"decision": "allow", "additional_context": context}

    @staticmethod
    def deny(reason: str) -> dict[str, Any]:
        """Refuse it. The agent reads ``reason``; for ``stop`` it goes back to work on it."""

        return {"decision": "deny", "reason": reason}

    @staticmethod
    def replace(output: Any, reason: str = "") -> dict[str, Any]:
        """Give ``output`` in place of a tool's result, or of the final answer."""

        return {"output": output, "reason": reason}


hook = _HookDecorator()
