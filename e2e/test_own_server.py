"""Journey: a script gives its agent a CLIO server of its own.

``sandbox=False`` holds only for a server the script starts: there a shell command writes
outside the workspace, on a server started without it the fence stops the same command,
and a server that runs already refuses the setting. The last case runs
``examples/sdk/own_server.py`` twice: the second run finds the server the first one left
up, which then stops by itself.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import psutil
import pytest
from conftest import MODEL_ID, REPO, Clio, _free_port, tool_turn, wait_for

from clio import LMStudio
from clio.deploy import Remote, shared_client
from clio.marketplace.default import Standard
from clio_agent import conf
from clio_agent.client.connection import SettingRefused
from clio_agent.client.deploy import _close_shared

pytestmark = pytest.mark.e2e

EXAMPLE = REPO / "examples" / "sdk" / "own_server.py"
PAGE = REPO / "site" / "src" / "content" / "docs" / "docs" / "python" / "where-clio-runs.mdx"


class Builder(Standard):
    """A builder that runs the project's commands."""

    model = LMStudio(MODEL_ID)


@pytest.fixture
def outside() -> Iterator[Path]:
    """A folder no fence grants: not a temporary one."""

    folder = Path.home() / f"clio-e2e-outside-{secrets.token_hex(4)}"
    folder.mkdir()
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


def _lives_in(process: psutil.Process, home: Path) -> bool:
    try:
        return process.environ().get("CLIO_AGENT_HOME") == str(home) and process.pid != os.getpid()
    except (psutil.Error, OSError):  # gone, or another account's
        return False


@pytest.fixture
def script(own_clio: Callable[..., Clio]) -> Iterator[Clio]:
    """The environment of a script on a machine with a home and a model, and no server."""

    machine = own_clio()  # never started: the scripts here start their own servers
    env = {
        key: value
        for key, value in machine.env().items()
        if key not in ("CLIO_AUTH_TOKEN", "CLIO_SERVE_MANAGED")
    }
    env |= {
        "CLIO_PORT": str(_free_port()),
        # Nothing here needs CLIO's optional packages: do not download them.
        "CLIO_SKIP_BACKGROUND_PACKAGE_PREP": "1",
        "CLIO_BROWSER_PREPARE_AT_START": "0",
    }
    before = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    conf.reload()
    yield machine
    _close_shared(in_process=False)
    left = [p for p in psutil.process_iter() if _lives_in(p, machine.home)]
    for process in left:  # a case that failed before its server ended, or its daemon
        with contextlib.suppress(psutil.Error):
            process.kill()
    psutil.wait_procs(left, timeout=15)
    os.environ.clear()
    os.environ.update(before)
    conf.reload()


def _play_write(machine: Clio, target: Path) -> None:
    machine.model.play(
        tool_turn(
            "write the file",
            "shell_bash",
            {"command": f"echo outside > '{target}'"},
            say="Writing it.",
            then="Tried it.",
        )
    )


# Starts two real servers of the script's own, one after the other.
@pytest.mark.timeout(900)
def test_only_a_server_the_script_starts_runs_without_the_fence(
    script: Clio, outside: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    fenced = Builder(workspace=script.workspace)
    row = shared_client()._request("GET", "/v1/system/sandbox", timeout=180).json()
    if not row["active"]:
        pytest.skip(f"this machine has no working write fence: {row['reason']}")
    _play_write(script, outside / "fenced.txt")
    result = fenced.run("Please write the file.")
    assert result.status == "completed", f"{result.error}{script.explain()}"
    assert not (outside / "fenced.txt").exists()
    fenced = result.settings["sandbox"]
    assert (fenced.value["state"], fenced.source) == (f"on ({row['mechanism']})", "server")

    free = Builder(sandbox=False, workspace=script.workspace)
    _play_write(script, outside / "free.txt")
    result = free.run("Please write the file.")
    assert result.status == "completed", f"{result.error}{script.explain()}"
    assert (outside / "free.txt").read_text(encoding="utf-8").strip() == "outside"
    unfenced = result.settings["sandbox"]
    assert (unfenced.value["state"], unfenced.source) == ("off", "instance")
    assert result.settings["on"].value != shared_client().options.base_url  # two servers
    banner = capfd.readouterr().err
    assert re.search(r"sandbox +off +instance", banner), banner


@pytest.mark.timeout(600)
def test_a_server_the_script_did_not_start_refuses_to_drop_the_fence(clio: Clio) -> None:
    target = Remote(clio.url, token=clio.token)
    before = len(clio.get("/v1/sessions?include_all_workspaces=true")["sessions"])
    with pytest.raises(SettingRefused) as refused:
        Builder(on=target, sandbox=False, workspace=clio.workspace).run("Build it.")
    assert str(refused.value).startswith(
        f"Builder asks for sandbox=False. The CLIO server at {clio.url} was not started"
    )
    assert "its sandbox is on" in str(refused.value)
    assert len(clio.get("/v1/sessions?include_all_workspaces=true")["sessions"]) == before
    shared_client(target).close()


# Starts one real server, uses it from two processes and waits for it to end.
@pytest.mark.timeout(900)
def test_the_next_run_of_the_example_attaches_to_the_server_the_first_left_up(
    script: Clio,
) -> None:
    source = EXAMPLE.read_text(encoding="utf-8")
    shown = re.findall(r"```python\n(.*?)```", PAGE.read_text(encoding="utf-8"), re.DOTALL)
    assert shown and all(block in source for block in shown), "the page shows other code"

    script.model.play([], default={"text": "In the workspace."})

    def run() -> str:
        done = subprocess.run(  # noqa: S603 - fixed argv
            [sys.executable, str(EXAMPLE), "--model", f"lm_studio/{MODEL_ID}", "--linger", "45"],
            cwd=script.workspace,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=400,
            check=False,
        )
        assert done.returncode == 0, f"{done.stdout}\n{done.stderr}{script.explain()}"
        assert "In the workspace." in done.stdout and "sandbox: off" in done.stdout
        return done.stderr

    def servers() -> list[int]:
        rows = [json.loads(p.read_text("utf-8")) for p in script.home.rglob("gact-server-*.pid")]
        return [row["pid"] for row in rows if psutil.pid_exists(row["pid"])]

    assert "started a CLIO server on port" in run()
    (pid,) = servers()
    second = run()
    assert "attached to the CLIO server at" in second and "an earlier script started it" in second
    assert servers() == [pid]
    wait_for(lambda: not servers(), 180, "the lingering server to stop by itself")
