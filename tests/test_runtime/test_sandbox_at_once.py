"""Fenced commands that start in the same moment, beside programs that already run."""

from __future__ import annotations

import subprocess
import threading
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from clio_agent.runtime import sandbox, sandbox_conformance
from clio_agent.runtime.command_environment import command_environ

pytestmark = pytest.mark.linux_fence

#: More than the plugins' servers and commands a busy CLIO has at once, each with its own fence.
_RUNNING = 40
_PAIRS = 200


# 400 commands of a few tenths of a second, eight at a time.
@pytest.mark.timeout(900)
@pytest.mark.parametrize("fence", ["codex", "landlock"])
def test_commands_that_start_together_all_run(
    fence: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "clio"))
    states = {state.mechanism: state for state in sandbox_conformance.available_states()}
    if (state := states.get(fence)) is None:
        pytest.skip(f"this host has no {fence} fence")

    def plan(folder: Path, command: str) -> sandbox.ConfinedSpawn:
        folder.mkdir(exist_ok=True)
        return sandbox.wrap_confined(
            "/bin/sh",
            ["-c", command],
            write_roots=[folder],
            profile=sandbox.PROFILE_SHELL,
            state=state,
            cwd=folder,
        )

    def run(number: int, together: threading.Barrier) -> str:
        """The error of one command, or nothing. Two of a pair share a folder, so a fence."""
        # Another program starts meanwhile, and the one that has run longest ends.
        servers.append(plan(tmp_path / f"server-{uuid.uuid4().hex}", "true"))
        servers.popleft().release()
        folder = tmp_path / f"pair-{number % 4}"
        together.wait()
        spawn = plan(folder, f'echo {number} > "$(mktemp -p .)" && echo {number}')
        try:
            done = subprocess.run(  # noqa: S603 - the fence's own argv
                [spawn.command, *spawn.args],
                cwd=folder,
                env=spawn.launch_env(command_environ(None)),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
                **spawn.popen_kwargs,
            )
        finally:
            spawn.release()
        if (done.returncode, done.stdout) == (0, f"{number}\n"):
            return ""
        return f"{number}: exit {done.returncode} {done.stdout} {done.stderr}"[-600:]

    # A shell stays open in each folder, and servers of their own run beside them.
    shells = [plan(tmp_path / f"pair-{n}", "true") for n in range(4)]
    servers = deque(plan(tmp_path / f"server-{n}", "true") for n in range(_RUNNING))
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            pairs = [(number, threading.Barrier(2)) for number in range(_PAIRS)]
            runs = [pool.submit(run, number, pair) for number, pair in pairs for _ in range(2)]
            failed = [said for one in runs if (said := one.result())]
    finally:
        for spawn in (*shells, *servers):
            spawn.release()
    assert not failed, f"{len(failed)} of {2 * _PAIRS}:\n" + "\n".join(failed[:5])
