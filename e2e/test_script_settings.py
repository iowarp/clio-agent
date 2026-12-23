"""Journey: a script says which tools and models its agent may use.

What the model was asked is the evidence: the tools each request offered, and the model it
named. The model is scripted, so this proves the mechanism and nothing about the agent's
own choices. The last case runs ``examples/sdk/settings.py``, whose code the website shows.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from conftest import MODEL_ID, REPO, Clio, tool_turn, wait_for

from clio import Conversation, LMStudio, SettingValue
from clio.deploy import Remote, shared_client
from clio.marketplace.default import Standard, core, delegation, shell
from clio.policy import All, Main, Sampling, ToolPolicy

pytestmark = pytest.mark.e2e

RUN_CODE = core.tools.run_python.name


class Worker(Standard):
    """Does what the script asks."""

    conversation = Conversation.coding


@pytest.fixture(scope="module")
def worker(clio: Clio) -> Iterator[Worker]:
    target = Remote(clio.url, token=clio.token)
    with Worker(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace) as agent:
        yield agent
    shared_client(target).close()


def _asked(clio: Clio, text: str) -> list[dict[str, Any]]:
    """The agent's requests whose latest message from the script holds ``text``."""

    return [r for r in clio.model.requests() if text in r["user"] and r["offered"]]


def _answers_soon(clio: Clio) -> bool:
    """Whether the server, which may still be ending an earlier case's work, answers now."""

    try:
        return bool(clio.get("/v1/health", timeout=0.5))
    except httpx.HTTPError:
        return False


# Boots one real server (clio-core daemon included) before the first run.
@pytest.mark.timeout(600)
def test_the_model_is_offered_only_what_the_policy_allows(clio: Clio, worker: Worker) -> None:
    clio.model.play([], default={"text": "Done."})
    shell_bash = shell.tools.shell_bash

    result = worker.run("policy one", tool_policy=ToolPolicy(deny=[shell_bash]))
    assert result.status == "completed", f"{result.error}{clio.explain()}"
    offered = set(_asked(clio, "policy one")[0]["offered"])
    assert shell_bash.name not in offered and "fs_read_file" in offered, clio.explain()

    worker.run("policy two", tool_policy=ToolPolicy(model=None, code=All))
    assert _asked(clio, "policy two")[0]["offered"] == [RUN_CODE], clio.explain()

    result = worker.run("policy three", sampling=Sampling(seed=7))
    assert shell_bash.name in _asked(clio, "policy three")[0]["offered"], clio.explain()
    assert result.settings["tool_policy"] == SettingValue({}, "server")


@pytest.mark.timeout(600)
def test_a_conversation_changes_its_settings_from_a_script_and_from_the_app(
    clio: Clio, worker: Worker
) -> None:
    clio.model.play([], default={"text": "Done."})
    shell_bash = shell.tools.shell_bash.name

    def offered(text: str) -> set[str]:
        return set(_asked(clio, text)[-1]["offered"])

    with worker.session() as chat:
        chat.run("change one")
        assert {shell_bash, "fs_read_file"} <= offered("change one"), clio.explain()
        chat.change(tool_policy=ToolPolicy(deny=[shell_bash]))
        chat.run("change two")
        assert shell_bash not in offered("change two"), clio.explain()
        # What the app's window sends.
        denied = {"tools.permissions": {"fs_read_file": "deny"}}
        shared_client(worker.on).request("PATCH", f"/v1/sessions/{chat.id}/settings", json=denied)
        result = chat.run("change three")
        now = offered("change three")
        assert shell_bash in now and "fs_read_file" not in now, clio.explain()
        assert result.settings["tool_policy"] == SettingValue(denied, "session")


@pytest.mark.timeout(600)
def test_the_title_is_written_by_the_fast_model(clio: Clio, worker: Worker) -> None:
    clio.model.play([], default={"text": "Done."})
    fast = LMStudio(f"{MODEL_ID}-fast")
    with worker.session(fast_model=fast) as chat:
        assert chat.run("Name this conversation. " + "It is about ospreys. " * 10).text
        titled = wait_for(
            lambda: [r for r in clio.model.requests() if r["model"] == fast.model],
            60,
            "the title call",
        )
    assert "ospreys" in titled[0]["user"]
    assert {r["model"] for r in _asked(clio, "ospreys")} == {MODEL_ID}, clio.explain()


@pytest.mark.timeout(600)
def test_a_subagent_runs_on_the_model_the_script_names(clio: Clio, worker: Worker) -> None:
    explore = delegation.subagents.explore
    clio.model.play(
        tool_turn(
            "look around",
            "spawn_agent_task",
            {"agent": explore.name, "task": "List the files."},
            say="Asking a subagent.",
            then="It looked around.",
        ),
        default={"text": "Nothing here."},
    )
    client = shared_client(worker.on)
    named = LMStudio(f"{MODEL_ID}-explorer")
    for model, ran in ((named, named.model), (Main, MODEL_ID)):
        result = worker.run("Please look around.", subagent_models={explore: model})
        assert result.status == "completed", f"{result.error}{clio.explain()}"
        path = f"/v1/sessions?parent_session_id={result.session_id}&include_all_workspaces=true"
        children = clio.get(path)["sessions"]
        assert children, clio.explain()
        choice = client.sessions.get(children[0]["id"]).metadata["model_choice"]
        assert (choice["source"], choice["ran"]["model_id"]) == ("script", ran), choice


@pytest.mark.timeout(600)
def test_the_settings_example_runs_and_is_what_the_website_shows(clio: Clio, tmp_path: Any) -> None:
    source = (REPO / "examples" / "sdk" / "settings.py").read_text(encoding="utf-8")
    page = REPO / "site" / "src" / "content" / "docs" / "docs" / "python" / "settings.mdx"
    shown = re.findall(r"```python\n(.*?)```", page.read_text(encoding="utf-8"), re.DOTALL)
    assert shown and all(block in source for block in shown), "the page shows other code"

    clio.model.play([], default={"text": "An empty list."})
    env = {
        **os.environ,
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
        **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(tmp_path)),  # its demo folder
    }
    for extra, task, offered in (
        ((), "Review mean.py", "fs_read_file"),
        (("--code-mode",), "In readings.csv", RUN_CODE),
    ):
        # The script starts a server of its own when none answers within its short check.
        wait_for(lambda: _answers_soon(clio), 120, "the server to answer promptly")
        done = subprocess.run(  # noqa: S603 - fixed argv
            [
                sys.executable,
                str(REPO / "examples" / "sdk" / "settings.py"),
                *("--model", f"lm_studio/{MODEL_ID}", *extra),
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
        assert "VERDICT: completed, mean.py unchanged" in done.stdout
        assert "attached to the CLIO server" in done.stderr
        asked = [r["offered"] for r in _asked(clio, task)]
        assert asked and offered in asked[0], clio.explain()
        assert shell.tools.shell_bash.name not in asked[0]
