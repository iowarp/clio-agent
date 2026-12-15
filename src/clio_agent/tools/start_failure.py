"""Typed words for a stdio server that cannot be started (DC5, HS5).

Two failures say more than "could not be started or reached", and both are recognised from
the error itself, never from its text:

* the declared command names no program (:class:`~clio_agent.tools.mcp_config.LauncherNotFound`):
  code :data:`LAUNCHER_MISSING_CODE`, the command in ``detail``;
* the operating system refused to run the executable
  (:mod:`clio_agent.tools.system_policy`): code ``blocked_by_system_policy``, the file in
  ``detail``.

The message is plain words with no exception class or stack. One description feeds the
connector row, the conversation's mount failure and the agent's tool-call error.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass

from clio_agent.tools import system_policy

#: The code the connector row carries for a command that names no program (what the
#: Tools settings page special-cases).
LAUNCHER_MISSING_CODE = "launcher_missing"
CODES = frozenset({LAUNCHER_MISSING_CODE, system_policy.REASON})


@dataclass(frozen=True)
class StartFailure:
    """``code``, the plain ``message``, and ``detail`` (the path or command at fault)."""

    code: str
    message: str
    detail: str

    @property
    def for_agent(self) -> str:
        """The message with its code, as the agent reads it."""

        return f"{self.message} (reason: {self.code})"


def names_a_path(command: str) -> bool:
    return os.path.isabs(command) or "/" in command or "\\" in command


def launcher_missing(command: str) -> StartFailure:
    """The failure for a declared ``command`` that names no program."""

    if not names_a_path(command):
        return StartFailure(LAUNCHER_MISSING_CODE, f"{command} is not on PATH.", command)
    if os.path.isdir(command):
        message = f"{command} is a folder, not a program."
    else:
        message = f"There is no file at {command}."
    return StartFailure(LAUNCHER_MISSING_CODE, message, command)


def _chain(exc: BaseException) -> Iterator[BaseException]:
    pending: list[BaseException] = [exc]
    seen: set[int] = set()
    while pending and len(seen) < 64:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        elif current.__context__ is not None:
            pending.append(current.__context__)


def describe(exc: BaseException) -> StartFailure | None:
    """The typed start failure in ``exc``'s chain, or ``None`` for any other error."""

    from clio_agent.tools.mcp_config import LauncherNotFound  # noqa: PLC0415 - cycle

    refused = system_policy.find(exc)
    if refused is not None:
        return StartFailure(system_policy.REASON, refused.message, refused.path)
    from clio_agent.tools.mcp_prepare import LAUNCHER_MISSING, PrepareError  # noqa: PLC0415

    for leaf in _chain(exc):
        if isinstance(leaf, LauncherNotFound):
            return launcher_missing(leaf.command)
        if isinstance(leaf, PrepareError) and leaf.reason == LAUNCHER_MISSING and leaf.command:
            return launcher_missing(leaf.command)
    return None


__all__ = [
    "CODES",
    "LAUNCHER_MISSING_CODE",
    "StartFailure",
    "describe",
    "launcher_missing",
    "names_a_path",
]
