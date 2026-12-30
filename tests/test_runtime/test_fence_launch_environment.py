"""A run that lists its variables still has its commands started by the fence.

The fence's own launcher reads where CODEX_HOME is. A person may keep it elsewhere, and a run
that lists the variables its commands see (``sandbox.env``) leaves it out of theirs.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client

from clio_agent.gact import run_sandbox
from clio_agent.gact.code_mode.kernels import Kernel
from clio_agent.runtime import sandbox


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-of-mine"))
    folder = tmp_path / "work"
    folder.mkdir()
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path))
    monkeypatch.setattr(sandbox, "_STATE", None)
    state = sandbox.install_sandbox()
    if not state.active:
        pytest.skip(f"this machine has no fence: {state.reason}")
    yield folder


async def test_a_shell_command_starts(workspace: Path) -> None:
    from clio_agent.tools.servers.shell_server import shell_server

    with run_sandbox.submitted({run_sandbox.ENV_KEY: ["CI"]}):
        async with Client(shell_server) as client:
            answer: Any = await client.call_tool(
                "bash", {"command": "echo it-ran", "cwd": str(workspace)}, raise_on_error=False
            )
    assert "it-ran" in str(answer.content), answer


def test_a_script_kernel_starts(workspace: Path) -> None:
    kernel = Kernel(("listed", "listed"), workspace)
    try:
        with run_sandbox.submitted({run_sandbox.ENV_KEY: ["CI"]}):
            kernel.ensure_started()
        assert kernel.process is not None and kernel.process.poll() is None
    finally:
        kernel.stop("the test ended")
