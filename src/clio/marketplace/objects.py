"""The objects a marketplace module holds: a plugin, its tools and its subagents.

Each is a name with facts attached. The server resolves by id against what it has
installed, so nothing here loads or runs a plugin.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Self

from clio.versions import PluginRef
from clio_agent.client.secret import Secret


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
    #: ``variable`` is one the plugin's own MCP servers read (``${NAME}``).
    kind: Literal["address", "sign-in", "secret", "value", "variable"]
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

    ``hdf5 >= "2.1"`` and ``hdf5.at("^2")`` give the plugin held to a version range. Calling
    it gives it its inputs: ``home_assistant(url=..., token=Secret.env("HA_TOKEN"))``.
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
    #: The inputs a script gave it, by calling it. Settings of a run, not of the plugin.
    given: tuple[tuple[str, Any], ...] = field(default=(), repr=False, compare=False)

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

    def __call__(self, **inputs: Any) -> Self:
        """This plugin with ``inputs``, for the runs of the agents that name it.

        An address or a value is text or a path; a secret is a ``Secret``.

        Raises:
            TypeError: It has no such input, or the value is of the wrong kind.
        """

        name = re.sub(r"\W", "_", self.id)
        for key, value in inputs.items():
            self._check_input(name, key, value)
        return replace(self, given=tuple({**dict(self.given), **inputs}.items()))

    def _check_input(self, name: str, key: str, value: Any) -> None:
        known = self._inputs()
        found = next((row for row in known or () if row.name == key), None)
        if known is not None and found is None:
            has = ", ".join(row.name for row in known)
            raise TypeError(
                f"{name} has no input {key!r}. "
                + (f"Its inputs: {has}." if has else "It has none.")
            )
        kind = found.kind if found is not None else "variable"
        secret = isinstance(value, Secret)
        if kind == "sign-in":
            raise TypeError(
                f"{name}'s {key!r} is a sign-in, which a run cannot give. Do it once: "
                "clio-agent setup <your script>."
            )
        if kind == "secret" and not secret:
            raise TypeError(
                f'{name}\'s {key!r} is a secret: give it as {key}=Secret.env("..."), or '
                "Secret(value)"
            )
        if secret and kind in ("address", "value"):
            raise TypeError(f"{name}'s {key!r} is not a secret; give it as text")
        if not secret and not isinstance(value, str | os.PathLike):
            raise TypeError(f"{name}'s {key!r} takes text or a path; got {value!r}")

    def _inputs(self) -> tuple[PluginInput, ...] | None:
        """What it takes; ``None`` when only the server knows."""

        return self.inputs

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
