"""Journey: a plugin somebody else wrote is accepted, and its code runs in a process of its own.

Its tool reads a folder for the agent and keeps what it found in the plugin's records. Its
behavior takes the patients' ids out of what the model is sent. Then the server is killed.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import psutil
import pytest
from conftest import Clio, tool_turn, wait_for

pytestmark = pytest.mark.e2e

PLUGIN = '''\
"""Counts runs, and keeps patients' ids from the model."""

import os
import re
from pathlib import Path

from clio import Capability, On, Plugin, Power, hook, tool
from clio.host import PluginHost


@tool
async def count_runs(folder: str, host: PluginHost) -> dict:
    """Count the runs in a folder of the workspace."""
    found = sorted(path.name for path in (Path(host.session.workspace) / folder).glob("*.csv"))
    await host.records.append("count", {"runs": len(found)})
    return {"runs": found, "process": os.getpid()}


@hook(On.before_model, title="Hide patient ids", may=[Power.change], fail_closed=True)
def hide(ev):
    return hook.change(view=ev.view.map_text(lambda text: re.sub(r"P\\d{6}", "[patient]", text)))


class LabRuns(Plugin):
    """Counts runs, and keeps patients' ids from the model."""

    tools = [count_runs]
    hooks = [hide]
    capabilities = [Capability.session, Capability.records]
'''


def _workers() -> list[psutil.Process]:
    found = []
    for process in psutil.process_iter():
        try:
            if any(part.endswith("worker_main.py") for part in process.cmdline()):
                found.append(process)
        except psutil.Error:
            continue
    return found


# Boots its own server (clio-core daemon included), makes the plugin's environment and runs a turn.
@pytest.mark.timeout(900)
def test_a_plugins_code_runs_in_its_own_process_and_reaches_the_agent(
    own_clio: Callable[..., Clio],
) -> None:
    before = {process.pid for process in _workers()}
    clio = own_clio()
    clio.start()
    clio.model.play(
        tool_turn(
            "Count the runs of P123456",
            "count_runs",
            {"folder": "runs"},
            say="Counting for P123456.",
            then="I was told: {{tool_result}}",
        )
        # The model is sent the text without the id, so it answers to that.
        + tool_turn(
            "Count the runs of [patient]",
            "count_runs",
            {"folder": "runs"},
            say="Counting.",
            then="I was told: {{tool_result}}",
        )
    )
    runs = clio.workspace / "runs"
    runs.mkdir()
    for name in ("run_01.csv", "run_02.csv"):
        (runs / name).write_text("t,x\n", encoding="utf-8")
    folder = clio.root / "lab_runs"
    folder.mkdir()
    (folder / "plugin.py").write_text(PLUGIN, encoding="utf-8")
    market = clio.post("/v1/plugins/marketplaces", {"source": str(folder)}, timeout=120.0)[
        "marketplace"
    ]
    trusted = clio.post(f"/v1/plugins/marketplaces/{market}/trust", timeout=120.0)
    assert not trusted.get("errors") and not trusted.get("diagnostics"), trusted
    sid = clio.post("/v1/sessions", {"workspace_id": "ws_default", "approval_mode": "bypass"})["id"]
    joined = httpx.patch(
        f"{clio.url}/v1/sessions/{sid}/agent",
        json={"add": ["lab-runs"]},
        headers=clio._headers(),
        timeout=120.0,
    )
    assert joined.status_code == 200, joined.text
    hooks = clio.get(f"/v1/hooks?session_id={sid}")["hooks"]
    runs_in = {row["plugin"]: row["run_type"] for row in hooks if row["plugin"]}
    # CLIO's own plugins run in the server.
    assert runs_in.pop("lab-runs") == "worker" and "worker" not in runs_in.values(), hooks

    with clio.client() as client:
        client.messages.post(sid, "Count the runs of P123456")
        wait_for(
            lambda: (
                len(client.messages.list(sid)) > 1 and client.sessions.get(sid).status == "idle"
            ),
            400,
            "the turn to end",
        )
        said = " ".join(m.text() for m in client.messages.list(sid) if m.role == "assistant")
    assert "run_01.csv" in said and "run_02.csv" in said, said + clio.explain()

    # The person's message has the id; no request to the model does.
    sent: list[Any] = [row["messages"] for row in clio.model.requests()]
    assert "[patient]" in str(sent) and "P123456" not in str(sent), clio.model.journal()

    mine = [process for process in _workers() if process.pid not in before]
    assert mine, clio.explain()
    clio.kill()
    wait_for(lambda: not [p for p in mine if p.is_running()], 60, "the plugin's process to end")
