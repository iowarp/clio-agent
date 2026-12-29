"""Journeys: a script's agent reaches the outside world, with nobody there to ask.

The first runs a script that lacks two things. With no terminal it stops before its session
and lists both; ``clio-agent setup`` asks for each at a pseudo-terminal; the same script
then runs, and its agent's tool answers from a server that got both. The second runs
``examples/sdk/outside_world.py``, whose agent reads a file of an attached folder. The third
runs on a model key of the script's own. The model is told what to call, so these show the
mechanism, not the agent's judgement.
"""

from __future__ import annotations

import hashlib
import os
import re
import select
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import MODEL_ID, REPO, Clio, part_text, tool_parts

from clio import Provider, Secret
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(os.name == "nt", reason="the setup command is driven at a pty"),
]

FIXTURES = REPO / "tests" / "fixtures"
EXAMPLE = REPO / "examples" / "sdk" / "outside_world.py"

SCRIPT = """
from clio import LMStudio, McpServer, PluginRoot, Secret
from clio.marketplace import Marketplace
from clio.marketplace.default import StandardAgent

ours = Marketplace.path({market!r})
keeper = ours.plugin("fixture-secret-skills")


class Keeper(StandardAgent):
    "A keeper that checks what it was given."

    model = LMStudio({model!r})
    plugins = [keeper(token=Secret.env("KEEPER_TOKEN"), where="attic")]
    mcp = [
        McpServer.stdio(
            "second", "python", ["-B", PluginRoot / "server.py", "--mode", "secret"],
            files=["server.py"],
            env={{"FIXTURE_TOKEN": Secret.vault("second-token")}},
        )
    ]


if __name__ == "__main__":
    result = Keeper.run("Check what you were given.")
    print("STATUS", result.status, result.error)
    print("SESSION", result.session_id)
"""


def environment(clio: Clio, tmp_path: Path) -> dict[str, str]:
    """A script beside ``clio``: its server is the default one, on CLIO's own port."""

    env = {
        **os.environ,
        "PYTHONPATH": str(REPO / "src"),
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
        "CLIO_CONNECTOR_CATALOG_DIRS": str(FIXTURES / "connectors"),
        **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(tmp_path)),
    }
    env.pop("KEEPER_TOKEN", None)
    return env


def python(script: Path, clio: Clio, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, str(script)],
        cwd=clio.workspace,
        env=environment(clio, tmp_path),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=400,
        check=False,
    )


def setup_at_a_terminal(
    script: Path, clio: Clio, tmp_path: Path, answers: dict[str, str]
) -> tuple[int, str]:
    """``clio-agent setup`` at a pty, typing each answer when its question appears."""

    import pty  # noqa: PLC0415 - not on Windows

    ours, theirs = pty.openpty()
    process = subprocess.Popen(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "clio_agent.ui.cli", "setup", str(script)],
        cwd=clio.workspace,
        env=environment(clio, tmp_path),
        stdin=theirs,
        stdout=theirs,
        stderr=theirs,
        start_new_session=True,
    )
    os.close(theirs)
    shown, asked, deadline = "", 0, time.monotonic() + 300
    left = dict(answers)
    while time.monotonic() < deadline:
        if not select.select([ours], [], [], 0.2)[0]:
            if process.poll() is not None:
                break
            continue
        try:
            shown += os.read(ours, 65536).decode("utf-8", "replace")
        except OSError:  # the command ended, and closed its side
            break
        for question, answer in list(left.items()):
            if re.search(question + r"[^\n]*\(hidden\): ", shown[asked:]):
                os.write(ours, f"{answer}\n".encode())
                asked = len(shown)
                del left[question]
    process.wait(timeout=60)
    os.close(ours)
    assert not left, f"never asked for {list(left)}:\n{shown}"
    return process.returncode, shown


def fingerprint(token: str) -> str:
    """What the fixture server says of the token it got."""

    return hashlib.sha256(token.encode()).hexdigest()[:12]


def sessions(clio: Clio) -> set[str]:
    return {row["id"] for row in clio.get("/v1/sessions")["sessions"]}


@pytest.mark.timeout(900)
def test_a_script_is_set_up_once_and_then_runs_alone(
    own_clio: Callable[..., Clio], tmp_path: Path
) -> None:
    clio = own_clio(
        extra_env={
            "CLIO_CONNECTOR_CATALOG_DIRS": str(FIXTURES / "connectors"),
            "CLIO_CONNECTOR_FIXTURE_PYTHON": sys.executable,
            "CLIO_CONNECTOR_FIXTURE_DIR": str(FIXTURES),
            # The script's own server is started as ``python``: this one, with fastmcp.
            "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.environ["PATH"])),
        }
    )
    clio.start()
    script = tmp_path / "keeper.py"
    script.write_text(
        SCRIPT.format(
            market=str(FIXTURES / "connectors" / "marketplace"),
            model=MODEL_ID,
        ),
        encoding="utf-8",
    )

    shutil.copy(FIXTURES / "connector_fixture_server.py", tmp_path / "server.py")

    # Nobody there and two things missing: it stops before its session, and names both.
    before = sessions(clio)
    refused = python(script, clio, tmp_path)
    assert refused.returncode != 0
    said = refused.stderr
    assert "MissingSetting" in said or "SetupRequired" in said, f"{said}{clio.explain()}"
    assert "needs 'token' (a secret); KEEPER_TOKEN is not set" in said
    assert "no secret is saved as 'second-token'" in said
    assert "Run: clio-agent setup keeper.py" in said
    assert sessions(clio) == before
    listed = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "clio_agent.ui.cli", "setup", str(script), "--check"],
        cwd=clio.workspace,
        env=environment(clio, tmp_path),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert listed.returncode == 1 and "no secret is saved as" in listed.stderr, listed.stderr

    code, shown = setup_at_a_terminal(
        script,
        clio,
        tmp_path,
        {"fixture-secret-skills: needs 'token'": "tok-attic-1", "second: needs": "tok-second-2"},
    )
    assert code == 0, f"{shown}{clio.explain()}"
    assert "Done. Run it:" in shown
    assert "tok-attic-1" not in shown and "tok-second-2" not in shown

    # The same script now runs: each server got its own secret, and the connector is on for
    # this conversation alone.
    clio.model.play(_check_both())
    done = python(script, clio, tmp_path)
    assert "STATUS completed None" in done.stdout, f"{done.stdout}{done.stderr}{clio.explain()}"
    session = re.search(r"SESSION (\S+)", done.stdout)
    assert session is not None
    with clio.client() as client:
        messages = client.messages.list(session[1])
    checked = [
        part_text(part)
        for part in tool_parts(messages, "fixture_secret_check")
        if part.type == "tool_result"
    ]
    assert len(checked) == 2, f"{checked}{clio.explain()}"
    (plugins,) = [text for text in checked if fingerprint("tok-attic-1") in text]
    assert '"where":"attic"' in plugins
    assert any(fingerprint("tok-second-2") in text for text in checked)
    assert clio.get("/v1/connectors/fixture-secret")["enabled"] is False

    record = clio.get(f"/v1/sessions/{session[1]}")
    assert record["metadata"]["script_settings"]["model"]["source"] == "class:Keeper"
    everything = f"{record}{clio.log_path().read_text(encoding='utf-8', errors='replace')}"
    assert "tok-attic-1" not in everything and "tok-second-2" not in everything


def _check_both() -> list[dict[str, Any]]:
    ask = {"user": "Check what you were given"}
    first, second = "fixture-secret_fixture_secret_check", "second_fixture_secret_check"
    return [
        {
            "when": {**ask, "step": 0},
            "reply": {"text": "Checking.", "calls": [{"name": first, "arguments": {}}]},
        },
        {
            "when": {**ask, "step": 1},
            "reply": {"text": "And the other.", "calls": [{"name": second, "arguments": {}}]},
        },
        {"when": {**ask, "step": 2}, "reply": {"text": "Both have what they need."}},
    ]


@pytest.mark.timeout(900)
def test_the_example_reads_a_folder_and_is_what_the_website_shows(
    clio: Clio, tmp_path: Path
) -> None:
    source = EXAMPLE.read_text(encoding="utf-8")
    page = REPO / "site/src/content/docs/docs/python/setup-and-secrets.mdx"
    shown = re.findall(r"```python\n(.*?)```", page.read_text(encoding="utf-8"), re.DOTALL)
    assert shown and all(block in source for block in shown), "the page shows other code"

    # The example beside its server's folder, on the scripted model.
    folder = tmp_path / "example"
    shutil.copytree(EXAMPLE.parent / "gauge_registry", folder / "gauge_registry")
    script = folder / "outside_world.py"
    script.write_text(
        source.replace('ClaudeCode("claude-sonnet-5-5")', f'LMStudio("{MODEL_ID}")').replace(
            "import ClaudeCode,", "import LMStudio,"
        ),
        encoding="utf-8",
    )
    code, said = setup_at_a_terminal(
        script, clio, tmp_path, {"registry: needs REGISTRY_KEY": "any-key"}
    )
    assert code == 0, f"{said}{clio.explain()}"

    ask = {"user": "Which gauge rose the most"}
    clio.model.play(_read_the_gauges(ask))
    done = python(script, clio, tmp_path)
    assert "VERDICT: the right gauge and its keeper" in done.stdout, (
        f"{done.stdout}{done.stderr}{clio.explain()}"
    )
    # The agent read the readings from the attached folder, and the keeper from the server.
    results = {r["after_tool"]: r["tool_result"] for r in clio.model.requests() if r["after_tool"]}
    assert "2024-06-03,4.6" in results["run_python"], results
    assert "Tom Lindqvist" in results["registry_keeper"], results
    assert "data       local" in done.stderr


def _read_the_gauges(ask: dict[str, Any]) -> list[dict[str, Any]]:
    """The model finds the attached folder, opens a file of it, and asks the registry."""

    def rule(step: int, say: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {
            "when": {**ask, "step": step},
            "reply": {"text": say, "calls": [{"name": name, "arguments": arguments}]},
        }

    code = (
        "status = await tools.call('connected_data_status')\n"
        "source = next(s for s in status['sources'] if s['label'] == 'gauges')\n"
        "where = {'source_id': source['id'], 'path': 'payette.csv'}\n"
        "file = await tools.call('connected_data_open', **where)\n"
        "text = await tools.call('workspace_resource_read', resource_id=file['resource_id'])\n"
        "print(text)\n"
    )
    return [
        rule(0, "Reading the gauges.", "run_python", {"code": code}),
        rule(1, "Asking who keeps it.", "registry_keeper", {"gauge": "payette"}),
        {
            "when": {**ask, "step": 2},
            "reply": {"text": "Payette rose the most. {{tool_result}} looks after it."},
        },
    ]


@pytest.mark.timeout(900)
def test_a_run_uses_the_key_its_script_names(
    own_clio: Callable[..., Clio], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a server the script did not start, each conversation with its own."""

    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "script-home"))
    clio = own_clio()
    clio.start()
    clio.model.play([{"when": {"user": "say"}, "reply": {"text": "Here."}}])
    on = Remote(clio.url, token=clio.token)

    def model(key: str) -> Provider:
        return Provider("lm_studio", MODEL_ID, api_key=Secret(key))

    with StandardAgent(on=on, workspace=clio.workspace, model=model("sk-first-run")) as agent:
        first = agent.run("Say something.")
        assert first.status == "completed", f"{first.error}{clio.explain()}"
        assert keys_used(clio) == {"Bearer sk-first-run"}, clio.explain()
        second = agent.run("Say something else.", model=model("sk-second-run"))
        assert second.status == "completed", f"{second.error}{clio.explain()}"
        assert keys_used(clio) == {"Bearer sk-first-run", "Bearer sk-second-run"}
    shared_client(on).close()
    assert "sk-first-run" not in clio.log_path().read_text(encoding="utf-8", errors="replace")


def keys_used(clio: Clio) -> set[str]:
    return {str(row.get("authorization")) for row in clio.model.requests()}
