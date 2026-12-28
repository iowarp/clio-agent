"""What a run of an external agent may set, and what is refused because the peer never gets it.

A peer runs its own loop, on its own prompt and tools. CLIO sends it text, answers what it
asks and stops it. So a setting or an attribute of the class either reaches the peer in one
of those ways, or :func:`check` refuses it before the session is made.

What reaches a peer:

* Every peer: ``timeout`` (the server's clock), ``workspace``, ``title``, ``metadata``,
  ``memory`` (whether CLIO remembers the conversation) and ``fast_model`` (CLIO's own
  helper work, such as titles).
* An ACP peer: ``model``; ``approval``, ``mode`` and ``tool_call`` hooks, for the calls it
  asks CLIO about; and, where it is given CLIO's tools (``mcp_bridge``), the class's
  ``mcp`` servers, the inputs of ``configure`` and the ``deny`` of a ``tool_policy``.
* ``output_schema`` is the peer's own report type, and nothing else.

``attended`` is accepted for an A2A peer although it asks nothing while it works: a
conversation started in the app can only be continued with it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio import definition
from clio.hooks import On
from clio.settings import Mode, SettingValue

if TYPE_CHECKING:
    from clio.external import ExternalAgent

_ASK_IN_TASK = "Say it in the task"
#: Settings no peer gets, and what to do instead.
_SETTINGS = {
    "max_turns": "it counts its own steps. Use timeout= to limit the run",
    "max_budget_usd": "CLIO cannot stop it at an amount. Use timeout= to limit the run",
    "turn_timeout": "it is not watched for progress. Use timeout= to limit the run",
    "effort": "it decides how hard its model thinks",
    "sampling": "it calls its model itself",
    "context": "it keeps and compacts its own conversation",
    "subagent_models": "it starts none of CLIO's subagents",
    "data": "it has none of CLIO's connected-data tools. Name the files in the task",
}
#: Settings an A2A peer, a service somewhere else, does not get either.
_A2A_SETTINGS = {
    "model": "it chooses its own model",
    "approval": "it does its work without asking CLIO",
    "mode": "CLIO cannot keep it from changing things. " + _ASK_IN_TASK,
    "tool_policy": "it does its work without asking CLIO",
    "sandbox": "it does not run on CLIO's machine",
}
#: Attributes of the class no peer gets.
_DEFINITION = {
    "instructions": "it has its own prompt. " + _ASK_IN_TASK,
    "skills": "it cannot load CLIO's skills. " + _ASK_IN_TASK,
    "tools": "it cannot call this script's functions",
    "subagents": "it starts none of CLIO's subagents",
}
#: Tools of CLIO a peer has its own of, so that it is never given these.
_OWN_TOOLS = ("fs_", "shell_", "web_fetch")
#: How a script decides what an ACP peer does with its own tools.
_DECIDE = "Decide what it asks to do with attended= or a hook on On.tool_call"


def settings_of(
    cls: type[ExternalAgent], given: Mapping[str, SettingValue]
) -> dict[str, SettingValue]:
    """``given``, less the class's ``title``: on a peer that is its display name."""

    return {
        name: row
        for name, row in given.items()
        if name != "title" or not row.source.startswith("class:")
    }


def check(cls: type[ExternalAgent], chosen: Mapping[str, SettingValue]) -> None:
    """Refuse everything ``cls`` and ``chosen`` ask of the peer that it never gets.

    Raises:
        ValueError: With each of them, and why it does not reach the peer.
    """

    problems = [*_definition_problems(cls), *_setting_problems(cls, chosen)]
    if problems:
        listed = "".join(f"\n  - {problem}" for problem in problems)
        raise ValueError(f"{cls.__name__} is an external agent and does not take:{listed}")


def check_message(cls: type[ExternalAgent], *, images: Any, files: Any, structured: bool) -> None:
    """Refuse what a message may carry for an agent of CLIO's own and a peer is not sent.

    Raises:
        ValueError: There are images, or files beside a structured task.
    """

    if images:
        raise ValueError(
            f"{cls.__name__} is an external agent and does not take images=: it is sent text. "
            "Name the image's path in the task."
        )
    if files and structured:
        raise ValueError(
            f"{cls.__name__} does not take files= beside a structured task: it is sent the task "
            "alone. Name the files in the task itself, or give the task as text."
        )


def report(cls: type[ExternalAgent], chosen: dict[str, SettingValue]) -> None:
    """Make the peer's report type the run's ``output_schema``; only its launcher writes one.

    Raises:
        ValueError: The run asks for another type, or for corrections.
    """

    if "output_schema" in chosen and chosen["output_schema"].value is not cls.report_type:
        raise ValueError(f"{cls.__name__} cannot change the peer's report type")
    if "output_retries" in chosen and chosen["output_retries"].value not in (None, 0):
        raise ValueError("Peer reports cannot be regenerated by a model")
    if cls.report_type is not None:
        chosen["output_schema"] = SettingValue(cls.report_type, "default")
        chosen["output_retries"] = SettingValue(0, "default")


# --------------------------------------------------------------------------- #
# pieces
# --------------------------------------------------------------------------- #


def _setting_problems(cls: type[ExternalAgent], chosen: Mapping[str, SettingValue]) -> list[str]:
    given = {
        name: row.value
        for name, row in chosen.items()
        if row.value is not None and row.source != "server"  # what the run was told it has
    }
    a2a = cls.protocol == "a2a"
    never = _SETTINGS | (_A2A_SETTINGS if a2a else {})
    problems = [f"{name}: {why}" for name, why in never.items() if _asks(name, given.get(name))]
    if given.get("configure") and not cls.mcp_bridge:
        problems.append(f"configure: {_NO_BRIDGE}")
    if not a2a:
        problems += _policy_problems(cls, given.get("tool_policy"))
        problems += _sandbox_problems(given.get("sandbox"))
    return problems


_NO_BRIDGE = "it is not given CLIO's tools, so it reaches no plugin's server"


def _asks(name: str, value: Any) -> bool:
    """Whether ``value`` asks for more than what a peer does anyway."""

    return bool(value) and not (name == "mode" and value == Mode.edit)


def _policy_problems(cls: type[ExternalAgent], policy: Any) -> list[str]:
    """A policy holds for the tools CLIO gives an ACP peer, not for those it has itself."""

    if policy is None:
        return []
    if not cls.mcp_bridge:
        return [f"tool_policy: it is given none of CLIO's tools. {_DECIDE}"]
    problems = []
    if policy.covers_every_tool:
        problems.append("tool_policy with model= or code=: it calls its tools itself. Use deny=")
    if own := [tool for tool in policy.deny if tool.startswith(_OWN_TOOLS)]:
        problems.append(f"tool_policy that denies {', '.join(own)}: it has its own. {_DECIDE}")
    return problems


def _sandbox_problems(asked: Any) -> list[str]:
    if asked is None:
        return []
    problems = []
    if asked.fence is False:
        problems.append("sandbox=False: CLIO starts it only inside the write fence")
    parts = [name for name in ("write", "env", "network") if getattr(asked.parts, name) is not None]
    if parts:
        problems.append(
            f"sandbox with {', '.join(parts)}: these hold for commands CLIO runs, not for the "
            "peer's own process"
        )
    return problems


def _definition_problems(cls: type[ExternalAgent]) -> list[str]:
    problems = [f"{name}: {why}" for name, why in _DEFINITION.items() if _defined(cls, name)]
    if cls.flow != "react":
        problems.append("flow: it runs its own loop")
    if _defined(cls, "mcp") and not cls.mcp_bridge:
        problems.append(f"mcp: {_NO_BRIDGE}")
    events = {hook.event for hook in _defined(cls, "hooks")}
    if cls.protocol != "a2a":
        events -= {On.tool_call}
    if events:
        only = "" if cls.protocol == "a2a" else "; only On.tool_call runs, for what it asks to do"
        problems.append(f"hooks on {', '.join(sorted(events))}: it runs its own loop{only}")
    return problems


def _defined(cls: type[ExternalAgent], name: str) -> list[Any]:
    """What ``cls`` and its parents give for the attribute ``name``, in one list."""

    found: list[Any] = []
    for _klass, value in definition.declared(cls, name):
        found += [value] if isinstance(value, str) else list(value)
    return [entry for entry in found if entry]


__all__ = ["check", "check_message", "report", "settings_of"]
