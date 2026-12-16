"""A foreground shell command that is handed to a background task while it runs.

A foreground ``bash`` call waits until its command and everything the command started
have exited. One that launched an application, a server or a prompt never ended: a call
to a spreadsheet program sat "running" for six minutes, and the agent could not look,
change course or do anything else. Nothing may be killed by a clock, so the call stops
waiting instead and returns the task it already is.

A foreground shell call is a Shell task from its first instant (``NativeTools.submit``
confirms custody and accepts the work before it waits). The process, its owned tree and
its output captures belong to that task's worker throughout; the waiting call only
watches. So the hand-off moves nothing and there is no gap in which a cancel could miss
the command: the call returns the task's receipt, the typed marker below and what the
command has printed so far. The command is not touched and nothing is decided for the
agent. It leaves the foreground in three ways:

- by time: the command is still running after ``limits.shell_foreground_background_after_s``
  (60 s by default; 0 never);
- by what it left behind: the command's own process has exited but something it started is
  still running, for ``limits.shell_leftover_background_after_s`` (3 s by default; 0 waits
  until all of it has exited). That is not a stuck command, and the result says so. The
  task keeps owning the program, so cancelling the task (or the session) still ends it;
- by the person: ``request_background(session_id)``, which the "send to background" route
  calls with the session's foreground scripts.

An explicit ``timeout_s`` is the command's own deadline: a command still running at that
time is killed with everything it started, moved to a task or not. A command that exited
in time has met it, so a program it left running is not killed by it.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable
from pathlib import Path
from typing import Any

from clio_agent.arc.task_types import SubmissionContext
from clio_agent.runtime import trace
from clio_agent.tools.servers.shell_server import shell_background_after_s, shell_leftover_after_s

__all__ = [
    "MOVED",
    "ShellForeground",
    "begin",
    "end",
    "lookup",
    "request_background",
    "running_commands",
]

#: The result's ``status`` when a foreground command was handed to a background task.
MOVED = "moved_to_background"

#: Why: the command ran long, or the person asked (``shell_foreground_backgrounded``), or
#: its shell finished while a program it started is still running.
REASON_BACKGROUNDED = "shell_foreground_backgrounded"
REASON_PROGRAM_RUNNING = "shell_program_still_running"

_POLL_S = 0.1
_RUNNING: dict[str, "ShellForeground"] = {}
_LOCK = threading.Lock()


def _short(command: str) -> str:
    """The command's first non-empty line, cut to 80 characters."""
    line = next((ln.strip() for ln in command.splitlines() if ln.strip()), "")
    return line if len(line) <= 80 else line[:77] + "..."


def _elapsed(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes} min {rest:02d} s" if minutes else f"{rest} s"


class ShellForeground:
    """One foreground shell call, watched by the call and fed by the command's worker."""

    def __init__(self, context: SubmissionContext) -> None:
        self.handle, self.session_id = context.handle, context.owner.session_id
        self.command = str(context.arguments.get("command") or "")
        self.limits = context.execution_limits
        self.started = time.monotonic()
        self.after_s = shell_background_after_s()
        self.leftover_s = shell_leftover_after_s()
        self.move = threading.Event()  # the person asked for the background
        self.exited_at: float | None = None
        self.exit_code: int | None = None
        self.tree: Any = None
        self.captures: list[Any] = []
        self.cwd: Path | None = None
        self.root: Path | None = None

    # The command's worker -----------------------------------------------------------

    def attach(self, process: Any, tree: Any, captures: list[Any], cwd: Path, root: Path) -> None:
        """The started command's owned tree and output captures (read, never changed)."""
        del process
        self.tree, self.captures, self.cwd, self.root = tree, captures, cwd, root

    def process_exited(self, exit_code: int | None) -> None:
        """The command's own process ended; what it started may still run."""
        self.exit_code, self.exited_at = exit_code, time.monotonic()

    # The waiting call ---------------------------------------------------------------

    def elapsed_s(self) -> float:
        return round(time.monotonic() - self.started, 1)

    def due(self) -> str:
        """Why the call should stop waiting now (``person``, ``time``, ``leftover``), or ``""``."""
        if self.move.is_set():
            return "person"
        now = time.monotonic()
        if self.after_s and now - self.started >= self.after_s:
            return "time"
        if (
            self.exited_at is not None
            and self.leftover_s
            and now - self.exited_at >= self.leftover_s
            and self.tree is not None
            and self.tree.active()
        ):
            return "leftover"
        return ""

    async def wait(self, settled: Awaitable[Any]) -> tuple[str, Any]:
        """Wait for ``settled`` (the task's settlement) until the call should move.

        Returns ``("", its result)``, or ``(why, None)`` when it should move; an error of
        the settlement is raised. ``settled`` is cancelled when the call moves."""
        future = asyncio.ensure_future(settled)
        try:
            while True:
                done, _ = await asyncio.wait({future}, timeout=_POLL_S)
                if done:
                    return "", future.result()
                if why := self.due():
                    return why, None
        finally:
            if not future.done():
                future.cancel()
                await asyncio.gather(future, return_exceptions=True)

    async def moved_result(self, receipt: dict[str, Any], why: str) -> dict[str, Any]:
        """The call's result when its command moved to the task: the typed marker, plain
        words for the model and what the command had printed so far."""
        from clio_agent.tools.result_room import pinned_room, room_from_limits  # noqa: PLC0415
        from clio_agent.tools.servers.shell_output import (  # noqa: PLC0415
            compose_output_fields,
            shell_result_room,
        )

        elapsed = self.elapsed_s()
        snapshots = [c.snapshot(c.spill_path.with_suffix(".moved.txt")) for c in self.captures]
        finished = self.exited_at is not None
        base = {
            "cwd": str(self.cwd or ""),
            "exit_code": self.exit_code if finished else None,
            "timed_out": False,
        }
        root, room = self.root or Path.cwd(), room_from_limits(self.limits)

        def build() -> dict[str, Any]:
            with pinned_room(room):
                return compose_output_fields(base, snapshots, root=root, budget=shell_result_room())

        fields = await asyncio.to_thread(build) if snapshots else base
        running = self.tree.members() if finished and self.tree is not None else []
        names = ", ".join(sorted({str(p["name"]) for p in running})) or "a program"
        command, handle, ran = _short(self.command), self.handle, _elapsed(elapsed)
        if finished:
            code = "" if self.exit_code is None else f" with exit code {self.exit_code}"
            moved = (
                f"The command finished{code} after {ran}; a program it started is still "
                f"running ({names})."
            )
            text = (
                f"{moved} That is not a stuck command: if the program was meant to stay open, "
                f"go on. It is held by background task {handle}, which ends when the program "
                "exits; cancel_tasks with the handle stops the program. The command's output "
                "is in stdout and stderr."
            )
            reason = REASON_PROGRAM_RUNNING
        else:
            by = (
                "you pressed Send to background"
                if why == "person"
                else f"it ran past {self.after_s:g} s"
            )
            moved = (
                f"`{command}` was still running after {ran}; moved to the background because {by}."
            )
            text = (
                f"{moved} It has been transferred to background task {handle} and was not "
                "stopped: it may be working or may be stuck, so look at its progress. "
                "stdout and stderr hold what it had printed so far; the exit code and the "
                "complete output arrive when it settles. observe_tasks shows new output, "
                "wait_tasks waits for it, get_task_result reads its result and cancel_tasks "
                "stops it and everything it started."
            )
            reason = REASON_BACKGROUNDED
        trace.event(
            "TOOLS",
            "shell_foreground_backgrounded by=%s elapsed_s=%s finished=%s task=%s",
            why,
            elapsed,
            finished,
            handle,
        )
        return {
            **receipt,
            **fields,
            "status": MOVED,
            "reason": reason,
            "task_status": receipt.get("status"),
            "moved_by": why,
            "moved": moved,
            "text": text,
            "elapsed_s": elapsed,
            "command_finished": finished,
            "still_running": running,
        }


def begin(context: SubmissionContext, background: bool) -> ShellForeground | None:
    """Watch a foreground shell call (None for anything else), by its task handle."""
    if background or context.tool != "bash":
        return None
    foreground = ShellForeground(context)
    with _LOCK:
        _RUNNING[foreground.handle] = foreground
    return foreground


def lookup(handle: str) -> ShellForeground | None:
    """The foreground call watching task ``handle``, for its command's worker."""
    with _LOCK:
        return _RUNNING.get(handle)


def end(handle: str) -> None:
    """The call no longer waits (it ended or moved); its worker keeps its own reference."""
    with _LOCK:
        _RUNNING.pop(handle, None)


def running_commands(session_id: str) -> list[dict[str, Any]]:
    """The session's foreground shell commands now running: label, elapsed seconds."""
    with _LOCK:
        calls = [c for c in _RUNNING.values() if c.session_id == session_id]
    return [{"label": _short(c.command), "elapsed_s": c.elapsed_s(), "calls": 0} for c in calls]


def request_background(session_id: str) -> int:
    """The person asks for the session's foreground shell commands to move to the
    background; the number asked to move."""
    with _LOCK:
        calls = [c for c in _RUNNING.values() if c.session_id == session_id and not c.move.is_set()]
    for call in calls:
        call.move.set()
    trace.event(
        "TOOLS",
        "shell_foreground_background_requested session=%s commands=%d",
        session_id,
        len(calls),
    )
    return len(calls)
