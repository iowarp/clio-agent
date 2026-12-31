"""Running one shell command outside CLIO's sandbox, after the person allows that command.

The fence (:mod:`clio_agent.runtime.sandbox`) confines every agent-spawned command to its
write roots, and a folder grant widens them. Some blocks no folder grant lifts: the
sandboxed child runs without the server account's privileges, so a server running as root
still cannot replace files another account owns inside a granted folder (a package
manager's download folders), and a system install never succeeds there. For those, the
agent asks to run that one command outside the sandbox (``shell_bash`` with
``outside_sandbox``): the permission gate always asks the person, whatever the approval
mode or the AI reviewer would do, and shows the exact command and the agent's reason.

A person's allow is recorded here for that exact command; the shell takes it once, within
:data:`APPROVAL_TTL_S`, and only then runs the command unfenced. A command that reached the
shell without a recorded allow is refused (``outside_sandbox_not_approved``), so a path
that skipped the gate fails closed. CLIO never takes a password: a command that needs one
(``sudo``) is still the person's to run in their own terminal.

What runs outside is counted here, commands and connector servers alike (:func:`spawn`), so
that whoever trusts files because the sandbox keeps an agent's hands off them can ask
:func:`ran_since`.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from clio_agent.runtime.sandbox import MECHANISM_NONE, ConfinedSpawn, SandboxResult

#: The ``shell_bash`` argument that asks for this.
ARGUMENT = "outside_sandbox"
#: Typed refusal when the shell gets the argument without a person's allow.
REASON_NOT_APPROVED = "outside_sandbox_not_approved"
#: How long a person's allow waits for its command to start.
APPROVAL_TTL_S = 600.0

_LOCK = threading.Lock()
_APPROVED: dict[str, float] = {}


class _Outside:
    """One thing that runs outside the sandbox, until it is ended."""

    going_on: set[_Outside] = set()
    last_ended: float | None = None

    def __init__(self) -> None:
        with _LOCK:
            self.going_on.add(self)

    def end(self) -> None:
        with _LOCK:
            if self in self.going_on:
                self.going_on.discard(self)
                _Outside.last_ended = time.monotonic()


@dataclass(frozen=True)
class _OutsideSpawn(ConfinedSpawn):
    mark: _Outside = field(default_factory=_Outside)

    def release(self) -> None:
        super().release()
        self.mark.end()


def spawn(command: str, args: Sequence[str], reason: str, *, github: bool = False) -> ConfinedSpawn:
    """The plan of a child that runs outside the sandbox, with the ``reason`` it may. It counts
    as running until it is released, as every spawn is once its child has ended. ``github`` is
    a command of the agent's, whose ``gh`` and Git work without having the sign-in here too."""

    argv, channel = [command, *args], ""
    environment: dict[str, str] = {}
    if github:
        from clio_agent.runtime.github_forward import without_fence  # noqa: PLC0415
        from clio_agent.tools.execution import get_active_tool_workspace_root  # noqa: PLC0415

        root = get_active_tool_workspace_root()
        command, more, environment, channel = without_fence(command, args, root)
        argv = [command, *more]
    return _OutsideSpawn(
        command=argv[0],
        args=argv[1:],
        env_overlay=environment,
        popen_kwargs={},
        result=SandboxResult(
            mechanism=MECHANISM_NONE,
            active=False,
            reason=reason,
            details={"net_child_id": channel} if channel else {},
        ),
    )


def ran_since(moment: float) -> bool:
    """Whether anything ran outside the sandbox at any time since ``moment``
    (``time.monotonic``)."""

    with _LOCK:
        ended = _Outside.last_ended
        return bool(_Outside.going_on) or (ended is not None and ended >= moment)


def requested(name: str, args: Mapping[str, Any]) -> bool:
    """Whether this tool call asks to run outside the sandbox."""
    return name == "shell_bash" and args.get(ARGUMENT) is True


def _key(command: str) -> str:
    return hashlib.sha256(command.strip().encode("utf-8")).hexdigest()


def approve(command: str) -> None:
    """Record a person's allow for exactly this command (the gate calls this)."""
    now = time.monotonic()
    with _LOCK:
        for key, at in list(_APPROVED.items()):
            if now - at > APPROVAL_TTL_S:
                del _APPROVED[key]
        _APPROVED[_key(command)] = now


def take(command: str) -> bool:
    """Use up the allow for exactly this command; ``False`` when there is none."""
    with _LOCK:
        at = _APPROVED.pop(_key(command), None)
    return at is not None and time.monotonic() - at <= APPROVAL_TTL_S


def card_summary(args: Mapping[str, Any]) -> str:
    """The permission card's title for an outside-the-sandbox command: the question only;
    the card shows the agent's ``access_reason`` beside it as the reason."""
    del args
    return "Run this command outside CLIO's sandbox?"
