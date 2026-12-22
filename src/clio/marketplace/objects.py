"""The objects a marketplace module holds: a plugin, its tools and its subagents.

Each is a name with facts attached. The server resolves by id against what it has
installed, so nothing here loads or runs a plugin.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from clio.versions import PluginRef


@dataclass(frozen=True)
class ToolRef:
    """A tool, by the name the agent sees, and the id of the plugin that brings it."""

    name: str
    plugin: str

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True)
class SubagentRef:
    """A subagent, by its name in the plugin that defines it."""

    name: str
    plugin: str

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True)
class PluginInput:
    """One value a plugin's connector takes from the person."""

    name: str
    kind: Literal["address", "sign-in", "secret", "value"]
    required: bool = True


class Names[Ref: (ToolRef, SubagentRef)]:
    """Named values as attributes: ``shell.tools.shell_bash``.

    A character Python does not allow in a name is written ``_``. A wrong name is an
    ``AttributeError`` that lists the valid ones.
    """

    def __init__(self, owner: str, what: str, refs: tuple[Ref, ...]) -> None:
        self._owner = owner
        self._what = what
        self._refs: dict[str, Ref] = {re.sub(r"\W", "_", ref.name): ref for ref in refs}

    def __getattr__(self, name: str) -> Ref:
        if name.startswith("__"):
            raise AttributeError(name)
        try:
            return self._refs[name]
        except KeyError:
            known = ", ".join(self._refs) or "none known to this SDK"
            raise AttributeError(
                f"{self._owner} has no {self._what} {name!r}. Its {self._what}s: {known}."
            ) from None

    def __iter__(self) -> Iterator[Ref]:
        return iter(self._refs.values())

    def __len__(self) -> int:
        return len(self._refs)

    def __dir__(self) -> list[str]:
        return list(self._refs)

    def __repr__(self) -> str:
        return f"<{self._what}s of {self._owner}: {', '.join(self._refs) or 'none'}>"


@dataclass(frozen=True)
class MarketplacePlugin:
    """A plugin or pack of a marketplace, usable in ``Agent.plugins`` and ``without``.

    ``hdf5 >= "2.1"`` and ``hdf5.at("^2")`` give the plugin held to a version range.
    """

    id: str
    marketplace: str
    title: str = ""
    description: str = ""
    kind: Literal["plugin", "pack"] = "plugin"
    tool_names: tuple[str, ...] = field(default=(), repr=False)
    subagent_names: tuple[str, ...] = field(default=(), repr=False)
    inputs: tuple[PluginInput, ...] = field(default=(), repr=False)
    #: The version range the plugin is held to; empty for any version.
    range: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "__doc__", f"{self.title}: {self.description}")

    @property
    def ref(self) -> str:
        """The reference an agent's definition carries: ``hdf5`` or ``hdf5@>=2.1``."""

        return str(PluginRef(self.id, self.range))

    @property
    def tools(self) -> Names[ToolRef]:
        """The tools this plugin declares, as attributes."""

        refs = tuple(ToolRef(name, self.id) for name in self.tool_names)
        return Names(self.id, "tool", refs)

    @property
    def subagents(self) -> Names[SubagentRef]:
        """The subagents this plugin defines, as attributes."""

        refs = tuple(SubagentRef(name, self.id) for name in self.subagent_names)
        return Names(self.id, "subagent", refs)

    def at(self, version_range: str) -> MarketplacePlugin:
        """This plugin held to ``version_range``: ``"^2"``, ``"~2.1"``, ``">=2.1,<3"``.

        Raises:
            VersionRangeError: The range could not be read.
        """

        PluginRef.parse(f"{self.id}@{version_range}")
        return replace(self, range=version_range.strip())

    def __ge__(self, version: Any) -> MarketplacePlugin:
        if not isinstance(version, str):
            return NotImplemented
        return self.at(f">={version}")


__all__ = ["MarketplacePlugin", "Names", "PluginInput", "SubagentRef", "ToolRef"]
