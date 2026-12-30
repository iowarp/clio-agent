"""Defined subagents and prompt files.

A defined subagent ships in the ``subagents/`` folder of the plugin it belongs
to and arrives or leaves with that plugin. Its prompt is composed from the
plugins it is given, the same way the main prompt is, plus its own prompt::

    reviewer = Subagent(
        "process-reviewer",
        prompt=PromptFile("prompt/reviewer.md"),
        plugins=["manufacturing", "pandas"],
    )

General subagents, launched at runtime with only a task prompt, come from the
``delegation`` plugin and need no definition. A role such as ``explore`` derives
its plugins from whoever delegates to it instead of naming them::

    explore = Subagent("explore", prompt=PromptFile("prompt/explore.md"),
                       derive=Derive.caller, effects=Effects.read)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from clio._paths import Place, placed
from clio.model import Prefers
from clio.versions import PluginRef


@dataclass(frozen=True)
class PromptFile:
    """A prompt read from a file, by its path from the plugin's folder. A module of a package's
    ``ai.iowarp.clio/subagents/`` writes it from ``ai.iowarp.clio/``."""

    path: str


class Derive(StrEnum):
    """Where a subagent's plugins come from when it names none."""

    #: The plugins of whoever delegates to it.
    caller = "caller"


class Effects(StrEnum):
    """What a subagent's tools may do."""

    #: Tools that declare no side effects run; every other tool is denied.
    read = "read"


@dataclass(frozen=True)
class Subagent:
    """A subagent defined by a plugin.

    ``tools`` is an optional allowlist; every name must be provided by the
    subagent's plugins. ``derive=Derive.caller`` makes its plugins the delegating
    agent's resolution (``plugins`` must then be empty). ``effects=Effects.read`` runs it
    under the read-only profile side sessions use: tools that declare no side effects
    run, every other tool is denied with a typed reason. ``description`` tells the delegating agent when to use it.
    ``internal`` marks a subagent the plugin's own server code starts (the memory
    curator): it resolves like any other, but no agent is offered it or may delegate
    to it.
    """

    id: str
    prompt: PromptFile | str = ""
    #: Ids, references or plugins imported from a marketplace module.
    plugins: list[Any] = field(default_factory=list)
    description: str = ""
    tools: list[str] | None = None
    prefers: Prefers | None = None
    flow: str = "react"
    max_iters: int = 0
    structured_outputs: dict[str, Any] = field(default_factory=dict)
    internal: bool = False
    derive: Derive | None = None
    effects: Effects | None = None
    _place: Place = placed()

    def describe(self) -> dict[str, Any]:
        """The declaration as data, read by the loader."""

        prompt: dict[str, str]
        if isinstance(self.prompt, PromptFile):
            prompt = {"file": self.prompt.path}
        else:
            prompt = {"text": str(self.prompt or "")}
        return {
            "id": self.id,
            "description": self.description,
            "prompt": prompt,
            "plugins": [str(PluginRef.parse(getattr(ref, "ref", ref))) for ref in self.plugins],
            "tools": list(self.tools) if self.tools is not None else None,
            "prefers": (self.prefers or Prefers()).to_dict(),
            "flow": self.flow,
            "max_iters": int(self.max_iters or 0),
            "structured_outputs": dict(self.structured_outputs or {}),
            "internal": bool(self.internal),
            "derive": str(self.derive or ""),
            "effects": str(self.effects or ""),
        }
