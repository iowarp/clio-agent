"""What a run may use: which tools the agent may call, sampling, and the main model.

::

    class Reviewer(StandardAgent):
        "Reviews a change by reading it."

        tool_policy = ToolPolicy(deny=[shell.tools.shell_bash, core.tools.run_python])
        sampling = Sampling(temperature=0.2, seed=7)
        subagent_models = {delegation.subagents.explore: Main}

These are values of settings (:mod:`clio.run_settings`): a class, an instance or a run
gives them, and they last for one session and its subagents.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, fields
from typing import Any, Final

from clio.marketplace.objects import ToolRef
from clio.tools import NativeToolRef, ToolSpec
from clio_agent.tools.tool_settings import RUN_CODE_TOOL

#: A tool: an imported one (``shell.tools.shell_bash``), the script's own, or its name.
type Tool = ToolRef | ToolSpec | NativeToolRef | str


def _tool_name(tool: Any) -> str:
    name = tool if isinstance(tool, str) else getattr(tool, "name", None)
    known = isinstance(tool, ToolRef | ToolSpec | NativeToolRef | str)
    if not known or not isinstance(name, str) or not name.strip():
        raise TypeError(f"a tool is an imported one (shell.tools.shell_bash) or its name: {tool!r}")
    if name == "*":
        raise ValueError("write All for every tool")
    return RUN_CODE_TOOL if name == "run_code" else name


def _names(where: str, tools: Any) -> tuple[str, ...]:
    if isinstance(tools, ToolRef | ToolSpec | NativeToolRef | str) or not isinstance(
        tools, Iterable
    ):
        raise TypeError(f"{where} takes a list of tools; got {tools!r}")
    return tuple(dict.fromkeys(_tool_name(tool) for tool in tools))


@dataclass(frozen=True)
class AllTools:
    """Every tool the agent has, whatever its plugins bring. Written :data:`All`."""

    excluded: tuple[str, ...] = ()

    def except_(self, *tools: Tool) -> AllTools:
        """Every tool but ``tools``."""

        return AllTools(tuple(dict.fromkeys((*self.excluded, *_names("except_", tools)))))

    def __contains__(self, name: object) -> bool:
        return name not in self.excluded

    def __str__(self) -> str:
        return "all" + (f" except {', '.join(self.excluded)}" if self.excluded else "")


#: Every tool the agent has: ``ToolPolicy(model=All)``, ``All.except_(shell.tools.shell_bash)``.
All: Final = AllTools()


class _NotGiven:
    def __repr__(self) -> str:
        return "<not given>"


_NOT_GIVEN: Final = _NotGiven()


@dataclass(frozen=True, init=False)
class ToolPolicy:
    """Who may call which tool.

    A tool is called by the model directly, or by code the model writes and runs
    (``run_code``)::

        ToolPolicy(model=All, code=None)     # the model calls each tool itself
        ToolPolicy(model=None, code=All)     # code mode: the model only writes code
        ToolPolicy(model=All, code=All)      # both
        ToolPolicy(deny=[shell.tools.shell_bash])      # as the plugins say, without this one

    Give ``model`` or ``code`` and the policy covers every tool: one on neither is denied,
    and the axis left out is empty. Give only ``deny`` and every other tool stays as its
    plugin declared it. ``deny`` wins over both.

    The agent is not told of a denied tool, and cannot call it. There is no "ask": nobody
    is there to answer.

    Args:
        model: Tools the model may call: :data:`All`, ``All.except_(...)``, a list, or
            ``None`` for none.
        code: Tools the model's code may call, the same way.
        deny: Tools nobody may call.

    Raises:
        TypeError: An entry is not a tool.
        ValueError: ``code`` allows tools and ``run_code``, which runs that code, is denied.
    """

    model: AllTools | tuple[str, ...] | None
    code: AllTools | tuple[str, ...] | None
    deny: tuple[str, ...]
    #: Whether ``model`` or ``code`` was given, so that the policy covers every tool.
    covers_every_tool: bool

    def __init__(
        self,
        model: AllTools | Iterable[Tool] | None | _NotGiven = _NOT_GIVEN,
        code: AllTools | Iterable[Tool] | None | _NotGiven = _NOT_GIVEN,
        deny: Iterable[Tool] = (),
    ) -> None:
        given = {"model": model, "code": code}
        for name, axis in given.items():
            kept = axis is None or isinstance(axis, _NotGiven | AllTools)
            value = axis if kept else _names(name, axis)
            object.__setattr__(self, name, None if isinstance(value, _NotGiven) else value)
        object.__setattr__(self, "deny", _names("deny", deny))
        covers = not all(isinstance(axis, _NotGiven) for axis in given.values())
        object.__setattr__(self, "covers_every_tool", covers)
        if self.code:
            if isinstance(self.code, tuple) and RUN_CODE_TOOL in self.code:
                raise ValueError(f"{RUN_CODE_TOOL} runs the code, so code itself cannot call it")
            left_out = isinstance(self.model, AllTools) and RUN_CODE_TOOL not in self.model
            if RUN_CODE_TOOL in self.deny or left_out:
                raise ValueError(
                    f"code= lets the model's code call tools, and {RUN_CODE_TOOL}, which runs "
                    "that code, is denied: allow it, or use code=None"
                )

    def __str__(self) -> str:
        parts = []
        if self.covers_every_tool:
            for name, axis in (("model", self.model), ("code", self.code)):
                text = ", ".join(axis) if isinstance(axis, tuple) else str(axis or "")
                parts.append(f"{name}: {text or 'none'}")
        if self.deny:
            parts.append(f"denied: {', '.join(self.deny)}")
        return "; ".join(parts) or "as the plugins declare"

    def to_settings(self) -> dict[str, dict[str, str | None]]:
        """The policy as the server's session settings ``tools.callers`` and
        ``tools.permissions`` (``*``: every tool not named; ``null``: as its plugin
        declares)."""

        callers: dict[str, str | None] = {}
        permissions: dict[str, str | None] = {}
        if self.covers_every_tool:
            rest = self._caller(None)
            if rest:
                callers["*"] = rest
            else:
                permissions["*"] = "deny"
            named: list[str] = []
            for axis in (self.model, self.code):
                named += axis.excluded if isinstance(axis, AllTools) else axis or ()
            for name in dict.fromkeys(named):
                caller = self._caller(name)
                if name == RUN_CODE_TOOL and (caller or self.code):
                    continue  # who calls it is fixed; whether it is offered is settled below
                if caller:
                    callers[name] = caller
                if bool(caller) != bool(rest):
                    permissions[name] = None if caller else "deny"
            if not rest and (self.code or self._caller(RUN_CODE_TOOL)):
                permissions[RUN_CODE_TOOL] = None
        for name in self.deny:
            callers.pop(name, None)
            permissions[name] = "deny"
        settings = {"tools.callers": callers, "tools.permissions": permissions}
        return {key: value for key, value in settings.items() if value}

    def _caller(self, name: str | None) -> str:
        """Who may call ``name`` (``None``: a tool the policy does not name)."""

        by_model, by_code = (
            isinstance(axis, AllTools) if name is None else name in (axis or ())
            for axis in (self.model, self.code)
        )
        if by_model and by_code:
            return "both"
        return "direct" if by_model else "code" if by_code else ""


@dataclass(frozen=True)
class Sampling:
    """How the model picks its words. What is left out stays as the server has it.

    A provider takes some of these and not others; one it does not take is left out of the
    request, and the server's log says so.
    """

    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None
    repetition_penalty: float | None = None
    seed: int | None = None
    #: The most tokens in one reply.
    max_tokens: int | None = None

    def __post_init__(self) -> None:
        for name, value in self.to_dict().items():
            whole = name in {"top_k", "seed", "max_tokens"}
            if isinstance(value, bool) or not isinstance(value, int if whole else int | float):
                noun = "whole number" if whole else "number"
                raise TypeError(f"Sampling {name} takes a {noun}; got {value!r}")

    def to_dict(self) -> dict[str, float | int]:
        """The values given."""

        values = {item.name: getattr(self, item.name) for item in fields(self)}
        return {name: value for name, value in values.items() if value is not None}


class MainModel:
    """The type of :data:`Main`."""

    def __repr__(self) -> str:
        return "Main"


#: In ``subagent_models``: the model the main agent runs on, whatever a run makes it.
Main: Final = MainModel()


__all__ = ["All", "AllTools", "Main", "MainModel", "Sampling", "Tool", "ToolPolicy"]
