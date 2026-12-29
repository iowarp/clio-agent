"""Journey: a script gives its agent a CLIO server of its own.

``sandbox=False`` holds only for a server the script starts: there a shell command writes
outside the workspace, on a server started without it the fence stops the same command,
and a server that runs already refuses the setting. A server started with a telemetry
collector exports a run in the caller's trace, and its agents' commands do not inherit what
it was started with. The server downloads neither a browser nor the document packages for
agents that did not use them. The last case runs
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
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psutil
import pytest
from conftest import MODEL_ID, REPO, Clio, _free_port, tool_turn, wait_for

from clio import LMStudio
from clio.deploy import Local, Remote, Telemetry, shared_client
from clio.marketplace.default import StandardAgent
from clio_agent import conf
from clio_agent.client.connection import SettingRefused
from clio_agent.client.deploy import _close_shared
from clio_agent.launch_settings import REASON_PREPARED_ON_FIRST_USE, SERVER_OWN_ENV

pytestmark = pytest.mark.e2e

EXAMPLE = REPO / "examples" / "sdk" / "own_server.py"
#: What the harness turns off for the servers it starts. A script's server needs neither.
PREPARE_AT_START = ("CLIO_BROWSER_PREPARE_AT_START", "CLIO_SKIP_BACKGROUND_PACKAGE_PREP")
PAGE = REPO / "site" / "src" / "content" / "docs" / "docs" / "python" / "where-clio-runs.mdx"


class Builder(StandardAgent):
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
        if key not in ("CLIO_AUTH_TOKEN", "CLIO_SERVE_MANAGED", *PREPARE_AT_START)
    }
    env |= {
        "CLIO_PORT": str(_free_port()),
        # A browser download would need this program: one begun by mistake fetches nothing.
        "PLAYWRIGHT_NODEJS_PATH": str(machine.home / "no-node"),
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
            {"command": f"echo outside > '{target}'; env | cut -d= -f1 >> '{target}'"},
            say="Writing it.",
            then="Tried it.",
        )
    )


def _assert_nothing_prepared() -> None:
    """The script's server left the browser and the document packages to a first use."""

    def outcomes() -> dict[str, str] | None:
        boot = shared_client()._request("GET", "/v1/health", timeout=60).json()["boot"]
        found = {step["name"]: step["outcome"] for step in boot["steps"]}
        steps = {name: found.get(name) for name in ("browser_runtime", "managed_packages")}
        return steps if all(steps.values()) else None

    steps = wait_for(outcomes, 120, "the server to decide what it prepares at start")
    assert set(steps.values()) == {REASON_PREPARED_ON_FIRST_USE}, steps


@pytest.fixture
def collector() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """An OTLP collector: its URL, and the spans it was sent."""

    spans: list[dict[str, Any]] = []

    class Collect(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            for resource in body.get("resourceSpans") or []:
                for scope in resource["scopeSpans"]:
                    spans.extend(scope["spans"])
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Collect)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", spans
    server.shutdown()
    server.server_close()


# Starts two real servers of the script's own, one after the other.
@pytest.mark.timeout(900)
def test_only_a_server_the_script_starts_runs_without_the_fence(
    script: Clio,
    outside: Path,
    collector: tuple[str, list[dict[str, Any]]],
    capfd: pytest.CaptureFixture[str],
) -> None:
    fenced = Builder(workspace=script.workspace)
    row = shared_client()._request("GET", "/v1/system/sandbox", timeout=180).json()
    if not row["active"]:
        pytest.skip(f"this machine has no working write fence: {row['reason']}")
    _play_write(script, outside / "fenced.txt")
    result = fenced.run("Please write the file.")
    assert result.status == "completed", f"{result.error}{script.explain()}"
    assert not (outside / "fenced.txt").exists()
    _assert_nothing_prepared()
    fenced = result.settings["sandbox"]
    assert (fenced.value["state"], fenced.source) == (f"on ({row['mechanism']})", "server")

    url, spans = collector
    on = Local(telemetry=Telemetry(url))
    free = Builder(sandbox=False, workspace=script.workspace, on=on)
    _play_write(script, outside / "free.txt")
    trace, span = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"
    result = free.run("Please write the file.", traceparent=f"00-{trace}-{span}-01")
    assert result.status == "completed", f"{result.error}{script.explain()}"
    wrote = (outside / "free.txt").read_text(encoding="utf-8").splitlines()
    assert wrote[0].strip() == "outside"
    # What the server was started with is its own: a CLIO this command started has its own.
    assert not [name for name in wrote[1:] if name in SERVER_OWN_ENV], wrote
    unfenced = result.settings["sandbox"]
    assert (unfenced.value["state"], unfenced.source) == ("off", "instance")
    assert result.settings["on"].value != shared_client().options.base_url  # two servers
    banner = capfd.readouterr().err
    assert re.search(r"sandbox +off +instance", banner), banner

    # The run ended moments ago: its spans leave as the server stops.
    assert result.trace_id == trace
    _close_shared(in_process=False)
    (turn,) = [row for row in spans if row["name"] == "clio.turn" and row["traceId"] == trace]
    assert turn["parentSpanId"] == span
    inside = [row for row in spans if row["parentSpanId"] == turn["spanId"]]
    assert any(row["name"].startswith("execute_tool") for row in inside), spans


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
