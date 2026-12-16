"""A foreground shell command is handed, still running, to a background Shell task.

Real native roots, a real clio-core store and real subprocesses. The thresholds are set
through their settings, as an operator would. Each case reads what the model is given
and what is left running afterwards.
"""

from __future__ import annotations

import asyncio
import sys
import textwrap
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psutil
import pytest
from fastmcp_tasks.client_models import ClientGetTaskResult

from clio_agent.arc.memory import ARCMemory
from clio_agent.arc.task_types import TaskOwner, TaskSnapshot
from clio_agent.gact.core_recovery import CoreRecovery
from clio_agent.gact.native_tools import NativeTools
from clio_agent.gact.task_history import TaskHistory

WINDOWS = sys.platform == "win32"
STAMP = "2026-12-15T04:00:00Z"
pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(180)]  # real roots, Core and processes


@pytest.fixture
def arc() -> Iterator[ARCMemory]:
    """A fresh ARCMemory on clio-core, in this test's namespace."""
    from clio_agent.arc.storage import make_arc_store

    memory = ARCMemory(store=make_arc_store(backend="cte"))
    try:
        yield memory
    finally:
        memory.clear_all()


def _owner(history: TaskHistory) -> TaskOwner:
    owner = TaskOwner(human_id="human", session_id="owner", assignment_id="task_parent")
    history.record_snapshot(
        TaskSnapshot(
            handle="task_parent",
            kind="Session",
            owner=owner,
            label="Shell foreground test",
            tool="conversation",
            invocation_id="human-assignment",
            created_at=STAMP,
            updated_at=STAMP,
            status="active",
        ),
        observation_id="parent",
    )
    return owner.model_copy(update={"parent_handle": owner.assignment_id})


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Memory-backed native roots, the workspace readable, both thresholds off."""
    for kind in ("SHELL", "STORAGE"):
        monkeypatch.setenv(f"CLIO_TASKS_{kind}_URL", "memory://")
        monkeypatch.setenv(f"CLIO_TASKS_{kind}_QUEUE", "")
        monkeypatch.setenv(f"CLIO_TASKS_{kind}_CONCURRENCY", "1")
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path))
    monkeypatch.setenv("CLIO_SHELL_FOREGROUND_BACKGROUND_AFTER_S", "0")
    monkeypatch.setenv("CLIO_SHELL_LEFTOVER_BACKGROUND_AFTER_S", "0")
    return tmp_path


def _script(folder: Path, name: str, body: str) -> Path:
    path = folder / name
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return path


def _python(script: Path) -> str:
    """A command that runs ``script`` with this interpreter, in the host's shell."""
    return f"& '{sys.executable}' '{script}'" if WINDOWS else f"'{sys.executable}' '{script}'"


def _pids(folder: Path, name: str, count: int = 1) -> list[int]:
    """The process ids a script wrote, once they are all there."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        path = folder / name
        if path.exists():
            found = path.read_text(encoding="utf-8").split()
            if len(found) >= count:
                return [int(item) for item in found]
        time.sleep(0.05)
    raise AssertionError(f"{name} never listed {count} process ids")


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


async def _call(
    native: NativeTools, owner: TaskOwner, folder: Path, command: str, timeout_s: float = 0
) -> dict[str, Any]:
    return await native.submit(
        "shell",
        "bash",
        {"command": command, "cwd": str(folder), "background": False, "timeout_s": timeout_s},
        kind="Shell",
        owner=owner,
        invocation_id=f"call-{time.monotonic_ns()}",
        workspace=str(folder),
        permissions={},
        confinement={},
        attribution={},
        execution_limits={},
        description="Foreground shell",
        background=False,
    )


class _Stack:
    """Native tools over a real store, started and stopped around a case."""

    def __init__(self, arc: ARCMemory) -> None:
        self.history = TaskHistory(arc)
        self.native = NativeTools(
            self.history, lambda _c: None, CoreRecovery(self.history), admission=lambda _t: None
        )

    async def __aenter__(self) -> _Stack:
        await self.native.__aenter__()
        self.owner = await self.history.io.run(_owner, self.history)
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.native.__aexit__(*exc)  # type: ignore[arg-type]


# A command that prints, records its own and a child's process id, then sleeps.
_TREE = """
    import os, subprocess, sys, time
    print("started", flush=True)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(@SECONDS@)"])
    with open("pids.txt", "w") as out:
        out.write(f"{os.getpid()} {child.pid}")
    time.sleep(@SECONDS@)
    print("done", flush=True)
    sys.exit(0)
"""


def _tree(seconds: int) -> str:
    return _TREE.replace("@SECONDS@", str(seconds))


async def test_a_command_past_its_time_becomes_a_task_that_waits_and_cancels(
    arc: ARCMemory, settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_SHELL_FOREGROUND_BACKGROUND_AFTER_S", "5")
    script = _script(settings, "work.py", _tree(12))
    async with _Stack(arc) as stack:
        started = time.monotonic()
        value = await _call(stack.native, stack.owner, settings, _python(script))
        waited = time.monotonic() - started

        assert 4.5 < waited < 10, "the call returns at the threshold, not when the command ends"
        assert value["status"] == "moved_to_background"
        assert value["reason"] == "shell_foreground_backgrounded"
        assert value["moved_by"] == "time" and value["command_finished"] is False
        assert value["exit_code"] is None and "started" in value["stdout"]
        assert value["handle"].startswith("task_") and value["handle"] in value["text"]
        assert "not stopped" in value["text"] and "stuck" in value["text"]
        print("MOVED BY TIME:", {k: value[k] for k in ("status", "reason", "moved", "text")})
        shell, child = _pids(settings, "pids.txt", 2)
        assert _alive(shell) and _alive(child), "nothing was stopped"

        done = await stack.native.await_settlement(value["handle"])
        assert done.terminal_at is not None
        assert done.result is not None
        reply = ClientGetTaskResult.model_validate(
            await stack.history.io.run(stack.history.read_content, done.result)
        )
        assert reply.result is not None
        final = reply.result["structuredContent"]
        assert (
            final["exit_code"] == 0 and "started" in final["stdout"] and "done" in final["stdout"]
        )

    # Cancelling the moved task instead ends the whole tree.
    (settings / "pids.txt").unlink()
    script = _script(settings, "work.py", _tree(60))
    async with _Stack(arc) as stack:
        value = await _call(stack.native, stack.owner, settings, _python(script))
        shell, child = _pids(settings, "pids.txt", 2)
        await stack.native.cancel(value["handle"])
        settled = await stack.native.await_settlement(value["handle"], allow_uncertainty=False)
        assert settled.status == "cancelled", settled.status
        deadline = time.monotonic() + 20
        while (_alive(shell) or _alive(child)) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        assert not _alive(shell) and not _alive(child)


# A program the command starts and leaves running, as a person's `Start-Process app` does.
_LEFT = """
    import os, time
    with open("left.txt", "w") as out:
        out.write(str(os.getpid()))
    time.sleep(120)
"""


def _launch(script: Path) -> str:
    if WINDOWS:
        return (
            f"Start-Process -FilePath '{sys.executable}' -ArgumentList '\"{script}\"' "
            "-WindowStyle Hidden; Write-Output launched"
        )
    return f"nohup '{sys.executable}' '{script}' >/dev/null 2>&1 & echo launched"


async def test_a_finished_command_with_a_program_left_running_says_so_and_stays_stoppable(
    arc: ARCMemory, settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_SHELL_FOREGROUND_BACKGROUND_AFTER_S", "60")
    monkeypatch.setenv("CLIO_SHELL_LEFTOVER_BACKGROUND_AFTER_S", "1")
    left = _script(settings, "left.py", _LEFT)
    async with _Stack(arc) as stack:
        started = time.monotonic()
        value = await _call(stack.native, stack.owner, settings, _launch(left), timeout_s=40)
        waited = time.monotonic() - started
        (program,) = _pids(settings, "left.txt")

        assert waited < 15, "the call does not wait for the program to exit"
        assert value["status"] == "moved_to_background"
        assert value["reason"] == "shell_program_still_running"
        assert value["command_finished"] is True and value["exit_code"] == 0
        assert "launched" in value["stdout"]
        assert program in {item["pid"] for item in value["still_running"]}
        assert "a program it started is still running" in value["moved"]
        assert "not a stuck command" in value["text"]
        print("COMMAND FINISHED, PROGRAM RUNNING:", {k: value[k] for k in ("moved", "text")})
        assert _alive(program)

        # The command met its own deadline by exiting: the deadline does not end the program.
        await asyncio.sleep(max(0.0, 43 - (time.monotonic() - started)))
        assert _alive(program), "the command's deadline killed the program it left running"

        # The task still owns the program: cancelling it ends the program.
        await stack.native.cancel(value["handle"])
        await stack.native.await_settlement(value["handle"], allow_uncertainty=False)
        deadline = time.monotonic() + 20
        while _alive(program) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        assert not _alive(program)


async def test_a_fast_command_is_unaffected(
    arc: ARCMemory, settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_SHELL_FOREGROUND_BACKGROUND_AFTER_S", "30")
    monkeypatch.setenv("CLIO_SHELL_LEFTOVER_BACKGROUND_AFTER_S", "1")
    async with _Stack(arc) as stack:
        value = await _call(stack.native, stack.owner, settings, "echo quick")
        assert value["pending"] is False and value["status"] == "completed"
        assert "reason" not in value and "moved_by" not in value
        reply = ClientGetTaskResult.model_validate(value["result"])
        assert reply.result is not None
        assert "quick" in reply.result["structuredContent"]["stdout"]
        print("FAST:", {k: value[k] for k in ("handle", "status", "pending")})


async def test_a_zero_threshold_never_moves_a_command(arc: ARCMemory, settings: Path) -> None:
    script = _script(settings, "work.py", _tree(4))
    async with _Stack(arc) as stack:
        started = time.monotonic()
        value = await _call(stack.native, stack.owner, settings, _python(script))
        assert time.monotonic() - started >= 4
        assert value["pending"] is False and "moved_by" not in value
        reply = ClientGetTaskResult.model_validate(value["result"])
        assert reply.result is not None
        assert reply.result["structuredContent"]["exit_code"] == 0
