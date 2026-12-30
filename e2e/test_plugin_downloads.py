"""Journey: an agent's plugins decide what CLIO downloads, and when.

A script's server is started with the downloads on and a stand-in for the browser's
installer. An agent without the browser starts none. Creating a conversation with one that
has it starts the download at once, before the agent does anything; the agent's first page
waits for it, shows how far it is, and opens when it is there.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import psutil
import pytest
from conftest import MODEL_ID, Clio, _free_port, tool_turn, wait_for

from clio import LMStudio, Runtime
from clio.deploy import shared_client
from clio.marketplace.default import BareboneAgent, browser
from clio_agent import conf
from clio_agent.client.deploy import _close_shared
from clio_agent.gact.browser import install

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(os.name == "nt", reason="the stand-in installer is a #! script"),
]

#: Playwright's installer for this journey: it reports half, then waits to be let go and
#: fails, as an installer without a network does.
STAND_IN = """#!{python}
import pathlib, sys, time
print("Downloading Chromium (playwright chromium v0) from https://example.invalid/c.zip")
print("|====    |  50% of 100 MiB", flush=True)
pathlib.Path("{started}").touch()
while not pathlib.Path("{finish}").exists():
    time.sleep(0.1)
print("Error: getaddrinfo ENOTFOUND example.invalid", file=sys.stderr)
print("code: 'ENOTFOUND'", file=sys.stderr)
sys.exit(1)
"""


class Plain(BareboneAgent):
    """An agent that needs nothing on this machine."""

    model = LMStudio(MODEL_ID)


class Surfer(BareboneAgent):
    """An agent with the browser."""

    model = LMStudio(MODEL_ID)
    plugins = [browser]


@pytest.fixture
def machine(own_clio: Callable[..., Clio], tmp_path: Path) -> Iterator[Clio]:
    """A machine whose scripts start their own server, with the browser's downloads on."""

    found = own_clio()
    node = tmp_path / "node"
    text = STAND_IN.format(
        python=sys.executable, started=tmp_path / "started", finish=tmp_path / "finish"
    )
    node.write_text(text, encoding="utf-8")
    node.chmod(0o755)
    env = {
        k: v for k, v in found.env().items() if k not in ("CLIO_AUTH_TOKEN", "CLIO_SERVE_MANAGED")
    }
    env |= {
        "CLIO_PORT": str(_free_port()),
        "CLIO_BROWSER_PREPARE_AT_START": "1",
        "PLAYWRIGHT_NODEJS_PATH": str(node),
    }
    before = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    conf.reload()
    yield found
    (tmp_path / "finish").touch()
    _close_shared(in_process=False)
    for process in psutil.process_iter():
        with contextlib.suppress(psutil.Error, OSError):
            if process.environ().get("CLIO_AGENT_HOME") == str(found.home):
                if process.pid != os.getpid():
                    process.kill()
    os.environ.clear()
    os.environ.update(before)
    conf.reload()


def _step() -> dict[str, Any] | None:
    boot = shared_client()._request("GET", "/v1/health", timeout=60).json()["boot"]
    rows = [*boot["steps"], *boot["running"]]
    return next((row for row in rows if row["name"] == Runtime.chromium), None)


# Starts one real server of the script's own.
@pytest.mark.timeout(900)
def test_the_browser_is_downloaded_for_an_agent_that_has_it_and_its_first_page_waits(
    machine: Clio, tmp_path: Path
) -> None:
    machine.model.play([], default={"text": "Done."})
    result = Plain(workspace=machine.workspace).run("Say something.")
    assert result.status == "completed", f"{result.error}{machine.explain()}"
    time.sleep(1)
    assert _step() is None and not (tmp_path / "started").exists()

    surfer = Surfer(workspace=machine.workspace)
    machine.model.play(
        tool_turn(
            "open the page",
            "browser_open",
            {"url": "http://127.0.0.1:9/"},
            say="Opening it.",
            then="It did not open.",
        )
    )
    with ThreadPoolExecutor(1) as script:
        running = script.submit(surfer.run, "Please open the page.")
        wait_for((tmp_path / "started").exists, 60, "the download to start")
        assert "outcome" not in (_step() or {"outcome": "none"})
        time.sleep(20)  # longer than an answer that gives up would take
        assert not running.done(), "the first page did not wait for the download"
        (tmp_path / "finish").touch()
        result = running.result(timeout=300)
    assert result.status == "completed", f"{result.error}{machine.explain()}"
    said = json.dumps(machine.model.requests()[-1]["messages"], default=str)
    assert install.REASON_INSTALL_FAILED in said, said[-3000:]
