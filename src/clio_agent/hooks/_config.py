"""``hooks.json``: the person's, the project's and the administrator's own hooks.

A file holds a flat list of entries, each with an ``id`` of its own. The user's file is read,
then the project's, then the administrator's; an entry takes the place of an earlier one with
its id. An entry CLIO cannot use is left out with a finding that names it, and the rest of the
file loads. :mod:`clio_agent.hooks._trust` then marks entries whose content changed since they
were trusted.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from clio.hooks import HOOK_EVENTS
from clio_agent.hooks._hook import MANAGED, Hook, HookKind, HookMatch, HookRun, anchored
from clio_agent.hooks._points import SEMANTIC_EVENT
from clio_agent.hooks._reasons import record_hook_reason
from clio_agent.plugins.records import Diagnostic

logger = logging.getLogger(__name__)

#: The names an entry's ``on`` may have.
KNOWN_EVENTS: frozenset[str] = frozenset({*HOOK_EVENTS.values(), SEMANTIC_EVENT})
#: Code of a finding, and typed reason, of an entry that is left out.
ENTRY_REFUSED = "hook_entry_refused"
#: The file's name in the user's configuration folder, and in a project's.
FILE = "hooks.json"
#: Seconds an entry with no ``timeoutMs`` may take.
DEFAULT_TIMEOUT_MS = 30000


@dataclass
class Entries:
    """What the hooks files hold: the entries, and what is wrong with the others."""

    hooks: list[Hook] = field(default_factory=list)
    findings: list[Diagnostic] = field(default_factory=list)

    def refuse(self, message: str, *, file: str, fix: str = "", hook_id: str = "") -> None:
        """Leave something out, and say so."""

        self.findings.append(Diagnostic("error", ENTRY_REFUSED, message, "", file, 0, fix))
        record_hook_reason(ENTRY_REFUSED, hook_id=hook_id, event="", error=message, file=file)


class _Refused(ValueError):
    """An entry cannot be used. ``fix`` says what to do."""

    def __init__(self, message: str, fix: str = "") -> None:
        super().__init__(message)
        self.fix = fix


def read_entries(rows: Any, *, source: str, scope: str = "") -> Entries:
    """The hooks in a file's ``hooks`` list."""

    found = Entries()
    if not isinstance(rows, Sequence) or isinstance(rows, str | bytes):
        found.refuse("'hooks' must be a list of entries", file=source)
        return found
    for number, row in enumerate(rows, start=1):
        hook_id = str(row.get("id") or "").strip() if isinstance(row, Mapping) else ""
        try:
            found.hooks.append(_entry(row, hook_id, source=source, scope=scope))
        except _Refused as exc:
            where = f"hook {hook_id!r}" if hook_id else f"entry {number}"
            found.refuse(f"{where}: {exc}", file=source, fix=exc.fix, hook_id=hook_id)
    return found


def _entry(row: Any, hook_id: str, *, source: str, scope: str) -> Hook:
    if not isinstance(row, Mapping):
        raise _Refused("an entry is an object")
    if not hook_id:
        raise _Refused("it has no 'id'", 'Give it one that stays the same, such as "scan".')
    timeout_ms = _number(row, "timeoutMs", DEFAULT_TIMEOUT_MS)
    return Hook(
        id=hook_id,
        on=_events(row, hook_id),
        run=_run(row),
        match=_match(row),
        timeout=timeout_ms / 1000 if timeout_ms > 0 else None,
        fail_closed=bool(row.get("failClosed", False)),
        enabled=bool(row.get("enabled", True)),
        source=source,
        scope=scope,
        loop_limit=_number(row, "loopLimit", 0),
        env=_env(row.get("env")),
    )


def _number(row: Mapping[str, Any], key: str, default: int) -> int:
    try:
        return int(row.get(key) or default)
    except (TypeError, ValueError):
        raise _Refused(f"{key!r} must be a whole number, not {row[key]!r}") from None


def _events(row: Mapping[str, Any], hook_id: str) -> frozenset[str]:
    given = row.get("on")
    if not isinstance(given, Sequence) or isinstance(given, str | bytes):
        raise _Refused("'on' must be a list of event names")
    named = {str(name) for name in given}
    if unknown := named - KNOWN_EVENTS:
        known = ", ".join(sorted(KNOWN_EVENTS))
        if unknown == named:
            raise _Refused(f"'on' names no event: {', '.join(sorted(unknown))}", f"Use {known}.")
        logger.warning(
            "[clio-hooks] hook %r names unknown events, which never happen: %s",
            hook_id,
            ", ".join(sorted(unknown)),
        )
    if not named:
        raise _Refused("'on' names no event")
    return frozenset(named & KNOWN_EVENTS)


def _match(row: Mapping[str, Any]) -> HookMatch:
    given = row.get("match") or {}
    if not isinstance(given, Mapping):
        raise _Refused("'match' must be an object")
    annotations = given.get("annotations") or {}
    if not isinstance(annotations, Mapping):
        raise _Refused("'match.annotations' must be an object")
    return HookMatch(
        tool=_pattern(given, "tool", whole=True),
        annotations={str(key): bool(value) for key, value in annotations.items()},
        args_pattern=_pattern(given, "argsPattern", whole=False),
    )


def _pattern(given: Mapping[str, Any], key: str, *, whole: bool) -> re.Pattern[str] | None:
    text = str(given.get(key) or "")
    if not text:
        return None
    try:
        return anchored(text) if whole else re.compile(text)
    except re.error as exc:
        raise _Refused(f"'match.{key}' is not a regular expression: {exc}") from exc


def _run(row: Mapping[str, Any]) -> HookRun:
    given = row.get("run") or {}
    if not isinstance(given, Mapping):
        raise _Refused("'run' must be an object")
    kind = str(given.get("type") or HookKind.command)
    if kind != HookKind.command:
        raise _Refused(
            f"run.type {kind!r} is not one CLIO can run",
            'Use "command" and have the program make the request.',
        )
    command = str(given.get("command") or "").strip()
    if not command:
        raise _Refused("'run' has no 'command'")
    args = given.get("args") or ()
    if not isinstance(args, Sequence) or isinstance(args, str | bytes):
        raise _Refused("'run.args' must be a list")
    return HookRun(HookKind.command, command=command, args=tuple(str(item) for item in args))


def _env(given: Any) -> tuple[str, ...]:
    """The names of the server's variables an entry asks for, checked."""

    from clio_agent.runtime.command_environment import check_name  # noqa: PLC0415 - app layer

    if given is None:
        return ()
    if not isinstance(given, Sequence) or isinstance(given, str | bytes):
        raise _Refused(
            "'env' is a list of variable names; the values come from the server's environment"
        )
    try:
        names = [check_name(name) for name in given]
    except ValueError as exc:
        raise _Refused(f"'env': {exc}") from exc
    if patterns := [name for name in names if "*" in name]:
        raise _Refused(f"'env' takes whole names, not {', '.join(patterns)}")
    return tuple(dict.fromkeys(names))


def read_file(path: Path, *, scope: str = "") -> Entries:
    """The hooks of one file; none when there is no such file."""

    if not path.is_file():
        return Entries()
    found = Entries()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        found.refuse(f"it cannot be read: {exc}", file=str(path))
        return found
    if not isinstance(data, Mapping):
        found.refuse('it must hold an object with a "hooks" list', file=str(path))
        return found
    return read_entries(data.get("hooks"), source=str(path), scope=scope)


def discover(
    *, user: Path | None, project: Path | None, managed: Path | None, managed_only: bool = False
) -> Entries:
    """The hooks of the three files. A later file's entry replaces one with its id.

    Args:
        user: The person's file; ``None`` leaves it out, as it does the other two.
        project: The project's.
        managed: The administrator's, when there is one.
        managed_only: The administrator lets only their own run.
    """

    found = Entries()
    merged: dict[str, Hook] = {}
    files = ((user, "user"), (project, "project"), (managed, MANAGED))
    for path, scope in files:
        if path is None:
            continue
        read = read_file(path, scope=scope)
        if scope == MANAGED and not path.is_file():
            read.refuse("the administrator's hooks file is not there", file=str(path))
        found.findings += read.findings
        merged |= {hook.id: hook for hook in read.hooks}
    found.hooks = [h for h in merged.values() if not managed_only or h.administrators]
    return found


__all__ = ["ENTRY_REFUSED", "FILE", "KNOWN_EVENTS", "Entries", "discover", "read_entries"]
