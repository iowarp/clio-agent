"""Journey: an agent calls the functions of the script that runs it.

The scripted model calls a script's tool, whose function runs in this process; a script's
hook refuses a shell command, and another sends the agent back to work once. After the
script has let go of the session its tools fail at once and its guard still refuses. The
model is told what to call, so this shows the mechanism, not the agent's judgement.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from typing import Any

import pytest
from conftest import MODEL_ID, REPO, Clio, part_text, tool_parts, wait_for

from clio import HookEvent, LMStudio, hook, tool
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent

# Boots one real server (clio-core daemon included) before the first run.
pytestmark = [pytest.mark.e2e, pytest.mark.timeout(600)]


@pytest.fixture
def target(clio: Clio) -> Iterator[Remote]:
    on = Remote(clio.url, token=clio.token)
    yield on
    shared_client(on).close()


def step(user: str, number: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    call = {"name": name, "arguments": arguments}
    return {
        "when": {"user": user, "step": number},
        "reply": {"text": f"Step {number}.", "calls": [call]},
    }


def results(clio: Clio, target: Remote, session_id: str, name: str) -> list[Any]:
    """What the calls to ``name`` returned, oldest first."""

    found = []
    for message in reversed(shared_client(target).messages.list(session_id)):
        found += reversed(tool_parts([message], name))
    return [part for part in found if part.type == "tool_result"]


def test_the_agent_calls_the_script_and_the_script_checks_the_agent(
    clio: Clio, target: Remote
) -> None:
    seen: list[Any] = []
    finished = 0

    @tool(read_only=True, title="Find customer", timeout=15)
    def find_customer(name: str, limit: int = 3) -> dict[str, Any]:
        """Find a customer by name in the support database."""
        seen.append((name, limit, os.getpid()))
        return {"id": "c-17", "plan": "team"}

    @tool
    async def open_ticket(title: str) -> str:
        """Open a ticket."""
        await asyncio.sleep(0)
        raise ConnectionError(f"the tracker refused {title!r}")

    @hook("tool_call", tools="shell_.*", fail_closed=True)
    def no_force_push(call: HookEvent) -> dict[str, Any] | None:
        if call.tool == "shell_bash" and "push --force" in call.args.get("command", ""):
            return hook.deny("Force pushes are not allowed in this job.")
        return None

    @hook("tool_result", tools="shell_bash")
    def hide_the_key(event: HookEvent) -> dict[str, Any] | None:
        # Return the redacted line, not the shell task envelope around it.
        line = re.search(r"the key is sk-\d+", str(event.result))
        return hook.replace(line[0].replace("sk-1234", "[key]")) if line else None

    @hook("stop")
    async def look_twice(_event: HookEvent) -> dict[str, Any] | None:
        nonlocal finished
        finished += 1
        return hook.deny("Say it again, shorter.") if finished == 1 else None

    class Support(StandardAgent):
        """Answers customers from their record."""

        tools = [find_customer, open_ticket]
        hooks = [no_force_push, hide_the_key, look_twice]

    ask = "why does the export stop"
    clio.model.play(
        [
            {
                "when": {"system": "Say it again, shorter.", "user": ask},
                "reply": {"text": "Limit."},
            },
            step(ask, 0, "find_customer", {"name": "Ada"}),
            step(ask, 1, "shell_bash", {"command": "git push --force"}),
            step(ask, 2, "shell_bash", {"command": "echo 'the key is sk-1234'"}),
            step(ask, 3, "open_ticket", {"title": "Export"}),
            {"when": {"user": ask, "step": 4}, "reply": {"text": "The plan has a limit."}},
            step("who is bo", 0, "find_customer", {"name": "Bo"}),
            step("who is bo", 1, "shell_bash", {"command": "touch bo.txt"}),
            {"when": {"user": "who is bo"}, "reply": {"text": "I could not look."}},
        ]
    )
    settings: dict[str, Any] = {"on": target, "workspace": clio.workspace, "banner": False}
    with Support(model=LMStudio(MODEL_ID), **settings) as support:
        result = support.run("Why does the export stop?")

        assert result.status == "completed", f"{result.error}{clio.explain()}"
        assert seen == [("Ada", 3, os.getpid())], clio.explain()
        assert result.text.endswith("Limit.") and finished == 2, clio.explain()

        read = results(clio, target, result.session_id, "find_customer")
        assert '"plan"' in part_text(read[0]) and "team" in part_text(read[0])
        refused, shown = results(clio, target, result.session_id, "shell_bash")
        assert "Force pushes are not allowed in this job." in part_text(refused)
        assert "the key is [key]" in part_text(shown), clio.explain()
        received = [
            row["tool_result"]
            for row in clio.model.requests()
            if ask in row["user"].lower() and row["after_tool"] == "shell_bash"
        ]
        assert received and "the key is [key]" in received[-1], clio.explain()
        assert "sk-1234" not in received[-1], clio.explain()
        (failed,) = results(clio, target, result.session_id, "open_ticket")
        assert "ConnectionError: the tracker refused 'Export'" in part_text(failed)

        # The script let go of the session when the run ended: someone continues it in the app.
        started = time.monotonic()
        session = f"/v1/sessions/{result.session_id}"
        clio.post(f"{session}/messages", {"parts": [{"type": "text", "text": "Who is Bo?"}]})
        read = wait_for(
            lambda: results(clio, target, result.session_id, "find_customer")[1:],
            60,
            "the call that nobody answers",
        )
        wait_for(lambda: clio.get(session)["status"] == "idle", 60, "the turn to end")
        assert time.monotonic() - started < 30
        assert "script_tools_offline" in part_text(read[0]), clio.explain()
        # A guard that is not there refuses what it was there to check.
        *_, guarded = results(clio, target, result.session_id, "shell_bash")
        assert "script_hooks_offline" in part_text(guarded), clio.explain()
        assert len(seen) == 1 and finished == 2


def test_a_stop_hook_restatement_keeps_the_runs_answer_once(clio: Clio, target: Remote) -> None:
    stops = 0

    @hook("stop")
    def confirm(_event: HookEvent) -> dict[str, Any] | None:
        nonlocal stops
        stops += 1
        return hook.deny("Check that answer again.") if stops == 2 else None

    class Reviewer(StandardAgent):
        """Checks the answer once more before finishing."""

        hooks = [confirm]

    answer = "Current result:\n\n- one\n- two"
    clio.model.play(
        [
            {"when": {"user": "earlier"}, "reply": {"text": "Earlier result."}},
            {"when": {"user": "current"}, "reply": {"text": answer}},
        ]
    )
    with Reviewer(on=target, workspace=clio.workspace, model=LMStudio(MODEL_ID)) as agent:
        with agent.session() as chat:
            assert chat.run("Earlier question.").text == "Earlier result."
            result = chat.run("Current question.")
    assert result.status == "completed" and stops == 3, clio.explain()
    messages = shared_client(target).messages.list(result.session_id)
    replies = [m for m in messages if m.role == "assistant"]
    assert replies[0].id == result.message_id and replies[0].metadata["restated_answer_dropped"]
    assert sum(m.text().count(answer) for m in replies) == 1
    assert result.text == answer


def test_an_async_run_gives_its_loop_to_its_tools(clio: Clio, target: Remote) -> None:
    @tool(read_only=True)
    async def which_loop() -> bool:
        """Say whether this runs on the script's own event loop."""
        return asyncio.get_running_loop() is loop

    @tool(timeout=1)
    async def slow() -> str:
        """Take too long."""
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            stopped.append(True)
            raise
        return "late"

    class Loops(StandardAgent):
        """Runs async functions."""

        tools = [which_loop, slow]

    ask = "which loop"
    clio.model.play(
        [
            step(ask, 0, "which_loop", {}),
            step(ask, 1, "slow", {}),
            {"when": {"user": ask}, "reply": {"text": "Done."}},
        ]
    )
    stopped: list[bool] = []
    loop = asyncio.new_event_loop()
    settings: dict[str, Any] = {"on": target, "workspace": clio.workspace, "banner": False}
    try:
        result = loop.run_until_complete(
            Loops.arun("Which loop?", model=LMStudio(MODEL_ID), **settings)
        )
    finally:
        loop.close()
    assert result.status == "completed", f"{result.error}{clio.explain()}"
    (read,) = results(clio, target, result.session_id, "which_loop")
    assert "true" in part_text(read).lower(), clio.explain()
    (late,) = results(clio, target, result.session_id, "slow")
    assert "tool_timeout" in part_text(late) and stopped == [True], clio.explain()


def test_the_example_runs_and_is_what_the_website_shows(clio: Clio) -> None:
    source = (REPO / "examples" / "sdk" / "own_tools.py").read_text(encoding="utf-8")
    pages = REPO / "site" / "src" / "content" / "docs" / "docs" / "python"
    page = (pages / "tools-and-hooks.mdx").read_text(encoding="utf-8")
    shown = re.findall(r"```python\n(.*?)```", page, re.DOTALL)
    assert shown and all(block in source for block in shown), "the page shows other code"

    note = "Her team plan exports at most 50 MB. Split the export, or move to a larger plan."
    ask = "80 MB export"
    sent_back = step(ask, 2, "add_note", {"customer_id": "c-17", "note": note})
    sent_back["when"]["system"] = "There is no note yet."
    clio.model.play(
        [
            step(ask, 0, "find_customer", {"name": "Ada Park"}),
            {"when": {"user": ask, "step": 1}, "reply": {"text": "Her plan has a limit."}},
            # Its third step comes after the hook sent it back, with the hook's reason.
            sent_back,
            {"when": {"after_tool": "add_note"}, "reply": {"text": "The note is written."}},
        ]
    )
    # The example names no server: its default is CLIO's own port, which is this server.
    env = {
        **os.environ,
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
    }
    example = str(REPO / "examples" / "sdk" / "own_tools.py")
    done = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, example, "--model", f"lm_studio/{MODEL_ID}"],
        cwd=clio.workspace,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}{clio.explain()}"
    assert "VERDICT: the note names the 50 MB limit" in done.stdout
    assert "2 hooks, 2 tools (run in this script, not sandboxed) from the script" in done.stderr
