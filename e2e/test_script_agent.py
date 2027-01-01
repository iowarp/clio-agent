"""Journey: a script defines an agent and runs it with ``Triage.run(...)``.

The script's agent is a shipped one without a plugin. It gets a file from outside the
workspace, does its work on a real server, and the script reads back the answer, the files
and who chose each setting. The second case runs out of time and then stops a run before
the model is asked; the third runs
``examples/sdk/triage.py`` itself, whose code the website's first Python page shows.
"""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import MODEL_ID, REPO, Clio, tool_turn, wait_for

from clio import Effort, LMStudio, Mode, SettingValue
from clio.deploy import Remote, shared_client
from clio.marketplace.default import ScienceAgent, StandardAgent, browser

pytestmark = pytest.mark.e2e


class Triage(StandardAgent):
    """A bug triager that writes down what it finds."""

    without = [browser]
    max_turns = 20


@pytest.fixture
def triage(clio: Clio) -> Iterator[Triage]:
    target = Remote(clio.url, token=clio.token)
    with Triage(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace) as agent:
        yield agent
    shared_client(target).close()


# Boots one real server (clio-core daemon included) before the first run.
@pytest.mark.timeout(600)
def test_a_script_runs_its_agent_and_reads_back_what_it_did(
    clio: Clio, triage: Triage, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    token = f"osprey-{secrets.token_hex(4)}"
    log = tmp_path / "crash.log"
    log.write_text(f"Traceback: {token}\n", encoding="utf-8")
    clio.model.play(
        tool_turn(
            "write down the crash",
            "write_file",
            {"path": "finding.md", "content": f"The crash is {token}.\n"},
            say="Writing it down.",
            then="Written to finding.md.",
        )
    )

    result = triage.run("Read the log and write down the crash.", files=[log], effort=Effort.high)

    assert result.status == "completed", f"{result.error}{clio.explain()}"
    # The answer alone; what the agent said before its tool call is in the whole text.
    assert result.text == "Written to finding.md.", clio.explain()
    assert result.transcript_text.startswith("Writing it down."), clio.explain()
    settings = result.settings
    assert settings["model"] == SettingValue(f"lm_studio/{MODEL_ID}", "instance")
    assert settings["workspace"] == SettingValue(str(clio.workspace), "instance")
    assert settings["max_turns"] == SettingValue(20, "class:Triage")
    assert settings["effort"] == SettingValue("high", "run")
    assert settings["mode"] == SettingValue("edit", "server")
    assert settings["memory"].source == settings["context"].source == "server"

    # The files are read over the API, after the call that ran the agent returned.
    (change,) = result.changes
    assert (Path(change.path).name, change.kind) == ("finding.md", "created")
    written = next(a for a in result.artifacts if a.name.endswith("finding.md"))
    assert written.read_bytes() == f"The crash is {token}.\n".encode()

    # What the server recorded: the agent, without the plugin, and the run's settings.
    client = shared_client(triage.on)
    row = clio.get(f"/v1/sessions/{result.session_id}")
    assert row["unattended"] if "unattended" in row else row["metadata"]["unattended"]
    assert row["conversation_mode"] == "coding"  # Triage carries no science plugins
    recorded = row["metadata"]["script_settings"]
    assert recorded["max_turns"] == {"value": 20, "source": "class:Triage"}
    agent = clio.get(f"/v1/sessions/{result.session_id}/agent")
    resolution = agent.get("resolution", agent)
    assert resolution["agent"]["ref"] == "script/triage"
    carried = {plugin["id"] for plugin in resolution["plugins"]}
    assert "shell" in carried and "browser" not in carried
    asked = next(m for m in client.messages.list(result.session_id) if m.role == "user")
    uploads = [part.model_extra or {} for part in asked.parts if part.type == "resource_ref"]
    assert [part["name"] for part in uploads] == ["crash.log"]

    banner = capfd.readouterr().err
    assert f"attached to the CLIO server at {clio.url}" in banner
    assert "script/triage  (standard - browser)" in banner
    assert re.search(r"model +lm_studio/clio-scripted +instance", banner)
    assert re.search(r"limits +20 turns +class:Triage", banner)
    assert "nobody is asked" in banner and clio.token not in banner

    # A conversation keeps the agent's settings, and an earlier session can be continued.
    with triage.session(id=result.session_id) as chat:
        again = chat.run("Anything else?")
        assert again.session_id == result.session_id and again.status == "completed"
        assert again.settings["max_turns"] == SettingValue(20, "server")
        assert "banner" in again.settings and capfd.readouterr().err == ""


# Boots one real server (clio-core daemon included) before the first run.
@pytest.mark.timeout(600)
def test_an_agent_runs_with_the_plugins_of_its_class(clio: Clio, triage: Triage) -> None:
    class Study(ScienceAgent):
        """A scientist who records what each run shows."""

    clio.model.play([], default={"text": "Done."})
    carried = {}
    for agent in (triage, Study(on=triage.on, model=LMStudio(MODEL_ID), workspace=clio.workspace)):
        result = agent.run("Say done.")
        assert result.completed, clio.explain()
        row = clio.get(f"/v1/sessions/{result.session_id}")
        resolved = clio.get(f"/v1/sessions/{result.session_id}/agent")
        plugins = {plugin["id"] for plugin in resolved.get("resolution", resolved)["plugins"]}
        carried[type(agent).__name__] = (row["conversation_mode"], "science-log" in plugins)
    # The science plugins come from the class, and the app is told how to show each.
    assert carried == {"Triage": ("coding", False), "Study": ("science", True)}


@pytest.mark.timeout(600)
def test_a_run_that_runs_out_of_time_is_cancelled(clio: Clio, triage: Triage) -> None:
    clio.model.play(
        [{"when": {"user": "the long refactor"}, "reply": {"text": "Done.", "delay_s": 60}}]
    )
    result = triage.run("Do the long refactor.", timeout=5)
    assert result.status == "cancelled", f"{result.status}: {result.error}{clio.explain()}"
    assert result.error is not None and result.error.details["reason"] == "timeout"
    assert result.settings["timeout"] == SettingValue(5, "run")
    assert result.duration_s < 45
    client = shared_client(triage.on)

    def cancelled() -> bool:
        return client.sessions.get(result.session_id).status == "cancelled"

    wait_for(cancelled, 60, "the cancelled session to settle")
    # The server keeps the same limit, and its own Stop can land once the turn is over.
    client.sessions.cancel(result.session_id)
    wait_for(cancelled, 10, "the cancelled session to stay cancelled after a late Stop")

    # A stop that lands while the turn is still being prepared ends the same way, and the
    # message it stopped is over: the next one is answered, and it alone.
    with triage.session() as chat:
        stream = chat.stream("Do the long refactor again.")
        items = []
        for item in stream:
            items.append(item)
            if len(items) == 1:
                stream.cancel()
        stopped = items[-1]
        assert stopped.status == "cancelled", f"{stopped.error}{clio.explain()}"
        assert stopped.duration_s < 45
        (completed,) = [e for e in items[:-1] if e.type == "message.completed"]
        assert completed.payload["stop_reason"] == "cancelled", clio.explain()
        assert stopped.message_id == completed.message_id

        after = chat.run("What is left to do?")
        assert after.status == "completed", f"{after.error}{clio.explain()}"
        answers = [m for m in client.messages.list(chat.id) if m.role == "assistant"]
        assert [m.stop_reason for m in answers] == ["end_turn", "cancelled"], clio.explain()
        assert len({m.turn_id for m in answers}) == 2, "the stopped message was answered"

        chat.rewind(to=stopped.message_id)
        assert client.messages.list(chat.id)[0].id == stopped.message_id


@pytest.mark.timeout(600)
def test_a_run_in_plan_mode_ends_with_its_plan(clio: Clio, triage: Triage) -> None:
    plan = "# Plan\n\n1. Seed the generator.\n2. Run the test 100 times.\n"
    clio.model.play(
        [
            *tool_turn("the flaky test", "plan_update", {"content": plan}, say="Plan.", then="")[
                :3
            ],
            *(
                {
                    "when": {"after_tool": "plan_update"},
                    "reply": {
                        "calls": [{"name": "plan_exit", "arguments": {"summary": "Seed it."}}]
                    },
                },
                {"when": {"after_tool": "plan_exit"}, "reply": {"text": "The plan is ready."}},
            ),
        ]
    )
    result = triage.run("How would you fix the flaky test?", mode=Mode.plan)
    assert result.status == "completed", f"{result.error}{clio.explain()}"
    assert result.text.strip() == plan.strip(), clio.explain()
    assert result.changes == []
    # Nobody reviews it, so nothing is left waiting and no turn follows the run.
    asked = clio.get(f"/v1/sessions/{result.session_id}/questions")["questions"]
    assert asked == []
    row = clio.get(f"/v1/sessions/{result.session_id}")
    assert (row["status"], row["mode"]) == ("idle", "plan")


@pytest.mark.timeout(600)
def test_the_triage_example_runs_and_is_what_the_website_shows(clio: Clio, tmp_path: Path) -> None:
    source = (REPO / "examples" / "sdk" / "triage.py").read_text(encoding="utf-8")
    page = REPO / "site" / "src" / "content" / "docs" / "docs" / "python" / "index.mdx"
    shown = re.findall(r"```python\n(.*?)```", page.read_text(encoding="utf-8"), re.DOTALL)
    assert shown and all(block in source for block in shown), "the page shows other code"

    clio.model.play(
        tool_turn(
            "bug report",
            "edit_file",
            {
                "path": "durations.py",
                "old_string": "total = int(amount)",
                "new_string": "total += int(amount)",
            },
            say="Fixing the sum.",
            then="Fixed: the loop overwrote the total.",
        )
    )
    # The example names no server: its default is CLIO's own port, which is this server.
    env = {
        **os.environ,
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
        **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(tmp_path)),  # its demo repository
    }
    done = subprocess.run(  # noqa: S603 - fixed argv
        [
            sys.executable,
            str(REPO / "examples" / "sdk" / "triage.py"),
            *("--model", f"lm_studio/{MODEL_ID}", "--tests", f"{sys.executable} -m unittest -v"),
        ],
        cwd=clio.root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}{clio.explain()}"
    assert "VERDICT: fixed and verified" in done.stdout
    assert "attached to the CLIO server" in done.stderr
