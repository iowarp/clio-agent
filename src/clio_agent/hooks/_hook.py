"""One hook as the server knows it: where it runs, for what, and what it may do.

A hook comes from a plugin's record, from an entry of ``hooks.json`` or, in ``clio.testing``,
straight from a ``@hook`` function. The chain and the dispatcher treat all of them alike;
:class:`HookKind` says which transport runs it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from clio.hooks import HOOK_EVENTS, HookSpec, On, Shows
from clio.hooks.events import HookEvent, StepEndEvent
from clio.hooks.words import Power
from clio_agent.hooks._actions import Pass, pass_of
from clio_agent.hooks._points import HookPoint, point_of, released_powers, runs_for

#: A name no tool has: a pattern that matches it matches every tool.
_NO_TOOL = "no_tool_has_this_name_5f1c"
#: The scope of an administrator's entry, which runs last, always, and in every mode.
MANAGED = "managed"
TRUSTED = "trusted"
_STEP_END = HOOK_EVENTS[On.step_end]
_TOOL_BATCH = HOOK_EVENTS[On.tool_batch]


class HookKind(StrEnum):
    """What runs a hook."""

    #: A function, in this process.
    python = "python"
    #: A function, in the plugin's own process.
    worker = "worker"
    #: A function of the script that started the conversation, in that script.
    script = "script"
    #: A program, on CLIO's own wire.
    command = "command"
    #: A program, on the wire of a Claude Code plugin.
    claude_code = "claude-code"


#: Hooks that are programs. They declare no powers: they have those of their point.
PROGRAMS = frozenset({HookKind.command, HookKind.claude_code})


@dataclass(frozen=True)
class HookMatch:
    """Which of a point's events a hook runs for. An empty match takes them all.

    Attributes:
        tool: An anchored pattern over the tool's name; for a command's expansion, over the
            command's (``plugin:command``).
        annotations: What the tool must say of itself: ``readOnly``, ``destructive`` and
            ``openWorld``.
        args_pattern: A pattern searched in the JSON of the call's arguments.
    """

    tool: re.Pattern[str] | None = None
    annotations: Mapping[str, bool] = field(default_factory=dict)
    args_pattern: re.Pattern[str] | None = None

    def names(self, tool: str) -> bool:
        """Whether ``tool`` is one the ``tool`` pattern singles out.

        A pattern that also matches a name no tool has (``.*``) singles out none, and no
        pattern names none.
        """

        return (
            self.tool is not None
            and self.tool.match(tool) is not None
            and self.tool.match(_NO_TOOL) is None
        )

    def matches(self, event: HookEvent) -> bool:
        """Whether the hook runs for ``event``."""

        if self.tool is not None:
            name = event.tool_name or str(getattr(event, "command_name", "") or "")
            if not self.tool.match(name):
                return False
        if self.annotations:
            said = annotations_of(event) or {}
            if any(bool(said.get(key)) != want for key, want in self.annotations.items()):
                return False
        if self.args_pattern is None:
            return True
        blob = json.dumps(dict(event.arguments), sort_keys=True, default=str)
        return self.args_pattern.search(blob) is not None


def annotations_of(event: HookEvent) -> dict[str, bool] | None:
    """What the tool of a call's event says of itself, by the names of ``hooks.json``."""

    if not hasattr(event, "read_only"):
        return None
    return {
        "readOnly": event.read_only,
        "destructive": getattr(event, "destructive", True),
        "openWorld": getattr(event, "open_world", True),
    }


def anchored(pattern: str) -> re.Pattern[str]:
    """``pattern`` for whole names: ``Write|Edit`` is those two, not every name with one.

    Raises:
        re.error: It is not a regular expression.
    """

    return re.compile(f"^(?:{pattern})$")


@dataclass(frozen=True)
class HookRun:
    """What the transport needs to run a hook."""

    kind: HookKind
    #: A program and its arguments.
    command: str = ""
    args: tuple[str, ...] = ()
    #: A plugin's function: the plugin's folder, the module in it and the name there.
    root: str = ""
    module: str = ""
    attr: str = ""
    #: The function itself, where nothing has to be loaded.
    function: Callable[..., Any] | None = None


@dataclass(frozen=True)
class Hook:
    """One hook.

    Attributes:
        id: ``<plugin>.<name>``, or the id of its ``hooks.json`` entry.
        on: The names of the events it runs on, as ``hooks.json`` writes them.
        run: What runs it.
        match: Which of those events it runs for.
        plugin: Its plugin; empty for an entry of ``hooks.json``.
        title: Its name in the interface.
        may: What it may do; ``None``: its author did not say.
        timeout: The most seconds one run may take; ``None``: no limit.
        fail_closed: A failure of the hook stops what it was asked about.
        purposes: The purposes of a model request it runs for; empty: as its powers say.
        shows: How a reply is shown until it has run; ``None``: its author did not say.
        offline_refuses: A script's hook refuses when its script is not running.
        scope: ``user``, ``project`` or ``managed`` for an entry, ``plugin:<id>`` for a plugin's.
        source: The file or the folder it comes from.
        trust: ``untrusted`` when its content changed since it was trusted; it does not run.
        fingerprint: Of an entry's content.
        enabled: An entry can be switched off in its file.
        loop_limit: How often an entry on ``Stop`` may send one turn back; 0: the general limit.
        env: The server's variables an entry's program is given: names, never values.
        npm: Whose npm packages a plugin's program imports (``PluginRecord.npm_owner``).
    """

    id: str
    on: frozenset[str]
    run: HookRun
    match: HookMatch = field(default_factory=HookMatch)
    plugin: str = ""
    title: str = ""
    may: tuple[Power, ...] | None = None
    timeout: float | None = None
    fail_closed: bool = False
    purposes: tuple[str, ...] = ()
    shows: Shows | None = None
    offline_refuses: bool = False
    scope: str = ""
    source: str = ""
    trust: str = TRUSTED
    fingerprint: str = ""
    enabled: bool = True
    loop_limit: int = 0
    env: tuple[str, ...] = ()
    npm: Mapping[str, Any] = field(default_factory=dict)

    @property
    def configured(self) -> bool:
        """It is a program, which says what it does only when it runs."""

        return self.run.kind in PROGRAMS

    @property
    def administrators(self) -> bool:
        """It is an administrator's: it runs last, always, and in every mode."""

        return self.scope == MANAGED

    @property
    def is_trusted(self) -> bool:
        """Its content is what was trusted."""

        return self.trust == TRUSTED

    def powers(self, point: HookPoint) -> frozenset[Power]:
        """What it may do at ``point``."""

        if self.configured:
            return point.actions
        if self.may is None:
            return released_powers(point)
        return frozenset(self.may) & point.actions

    def pass_at(self, point: HookPoint) -> Pass:
        """The pass it runs in at ``point``."""

        return pass_of(self.powers(point))

    def runs_on(self, event: str) -> bool:
        """Whether it can run on ``event`` at all, whatever the event says."""

        named = event in self.on or (event == _STEP_END and _TOOL_BATCH in self.on)
        return self.enabled and self.is_trusted and named

    def runs_for(self, event: HookEvent) -> bool:
        """Whether it runs for this very event."""

        if not self.runs_on(event.event) or not self.match.matches(event):
            return False
        if self._sees_batch(event) and not event.calls:  # type: ignore[attr-defined]
            return False  # a step without a call is no batch
        purpose = getattr(event, "purpose", None)
        if purpose is None:
            return True
        return runs_for(self.purposes, self.powers(point_of(event.event)), purpose)

    def sees(self, event: HookEvent) -> HookEvent:
        """``event`` as this hook is given it: a step under the name the hook declared."""

        if not self._sees_batch(event):
            return event
        return replace(event, event=_TOOL_BATCH)

    def _sees_batch(self, event: HookEvent) -> bool:
        return isinstance(event, StepEndEvent) and _STEP_END not in self.on

    @classmethod
    def of(cls, spec: HookSpec, plugin: str = "") -> Hook:
        """The hook of a ``@hook`` function, run in this process."""

        return cls(
            id=f"{plugin}.{spec.id}" if plugin else spec.id,
            on=frozenset({HOOK_EVENTS[spec.event]}),
            run=HookRun(HookKind.python, function=spec.function),
            match=HookMatch(tool=anchored(spec.tools) if spec.tools else None),
            plugin=plugin,
            title=spec.title,
            may=spec.may,
            timeout=spec.timeout,
            fail_closed=bool(spec.fail_closed),
            purposes=spec.purposes,
            shows=spec.shows,
            scope=f"plugin:{plugin}" if plugin else "",
        )

    @classmethod
    def of_row(cls, row: Mapping[str, Any]) -> Hook:
        """The hook of a plugin's resolved record (``plugins/resolve.py``)."""

        foreign = row.get("dialect") == HookKind.claude_code
        kind = HookKind.claude_code if foreign else HookKind(str(row["kind"]))
        tools = str(row.get("tools") or "")
        root = str(row.get("root") or "")
        may = row.get("may")
        program = kind in PROGRAMS
        return cls(
            id=str(row["id"]),
            on=frozenset({str(row["event"])}),
            run=HookRun(
                kind,
                command=str(row.get("command") or ""),
                args=tuple(row.get("args") or ()),
                root=root,
                module=str(row.get("module") or ""),
                attr=str(row.get("attr") or ""),
            ),
            match=HookMatch(tool=anchored(tools) if tools else None),
            plugin=str(row.get("plugin") or ""),
            title=str(row.get("title") or ""),
            may=None if may is None else tuple(Power(word) for word in may),
            timeout=int(row.get("timeout_ms") or 30000) / 1000 if program else row.get("timeout"),
            fail_closed=bool(row.get("fail_closed")),
            purposes=tuple(row.get("purposes") or ()),
            shows=Shows(row["shows"]) if row.get("shows") else None,
            offline_refuses=row.get("offline") == "refuse",
            scope=f"plugin:{row.get('plugin', '')}",
            source=root,
            env=tuple(row.get("env") or ()),
            npm=dict(row.get("npm") or {}),
        )


__all__ = [
    "MANAGED",
    "PROGRAMS",
    "TRUSTED",
    "Hook",
    "HookKind",
    "HookMatch",
    "HookRun",
    "anchored",
    "annotations_of",
]
