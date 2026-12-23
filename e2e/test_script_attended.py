"""Journey: a script answers its agent through callbacks instead of nobody being asked.

The agent wants to write outside its workspace, asks a question, and asks a script whose
function never returns. Each case reads what the agent's next step was told. The last one
runs ``examples/sdk/attended.py``, whose code the website's page shows.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import MODEL_ID, REPO, Clio, part_text, tool_parts, tool_turn

from clio import (
    Allow,
    Approval,
    AskedPermission,
    AskedQuestion,
    Attended,
    Conversation,
    Deny,
    LMStudio,
    SettingValue,
)
from clio.deploy import Remote, shared_client
from clio.marketplace.default import Standard, browser

# Boots one real server (clio-core daemon included) before the first run.
pytestmark = [pytest.mark.e2e, pytest.mark.timeout(600)]


class Migrator(Standard):
    """A database engineer who writes migrations."""

    without = [browser]
    conversation = Conversation.coding


@pytest.fixture
def migrator(clio: Clio) -> Iterator[Migrator]:
    target = Remote(clio.url, token=clio.token)
    with Migrator(
        on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace, banner=False
    ) as agent:
        yield agent
    shared_client(target).close()


def _unasked(request: object) -> Allow:
    pytest.fail(f"nothing should have asked: {request}")


def _told(clio: Clio, migrator: Migrator, session_id: str, tool: str) -> str:
    """What the agent's next step read as the result of its call to ``tool``."""

    parts = tool_parts(shared_client(migrator.on).messages.list(session_id), tool)
    assert parts, clio.explain()
    return "\n".join(part_text(part) for part in parts)


def test_a_refused_permission_is_what_the_agent_reads(
    clio: Clio, migrator: Migrator, tmp_path: Path
) -> None:
    outside = tmp_path / "elsewhere" / "schema.sql"
    clio.model.play(
        tool_turn(
            "copy the schema",
            "write_file",
            {"path": str(outside), "content": "create table users();\n"},
            say="Copying it.",
            then="I was told: {{tool_result}}",
        )
    )
    asked: list[AskedPermission] = []

    def on_permission(request: AskedPermission) -> Allow | Deny:
        asked.append(request)
        return Deny("This job may only edit the workspace.")

    result = migrator.run(
        "Please copy the schema.",
        attended=Attended(question=_unasked, permission=on_permission),
        approval=Approval.ask,
    )

    assert result.status == "completed", f"{result.error}{clio.explain()}"
    (request,) = asked
    assert (request.tool, request.path) == ("fs_write_file", str(outside))
    assert request.session_id == result.session_id and request.summary
    assert not outside.exists()
    assert "This job may only edit the workspace." in result.text, clio.explain()
    assert "Traceback" not in result.text, "the agent read where the refusal was raised"
    (refusal,) = result.refused
    assert (refusal["what"], refusal["reason"]) == ("fs_write_file", "attended_denied")
    assert result.settings["approval"] == SettingValue("ask", "run")
    row = clio.get(f"/v1/sessions/{result.session_id}")
    assert not row["metadata"].get("unattended") and row["approval_mode"] == "ask"


def test_an_allowed_call_runs_and_a_silent_function_is_a_refusal(
    clio: Clio, migrator: Migrator
) -> None:
    clio.model.play(
        tool_turn(
            "add the migration",
            "write_file",
            {"path": "migration.sql", "content": "alter table users add email text;\n"},
            say="Writing it.",
            then="I was told: {{tool_result}}",
        )
    )
    allowed = migrator.run(
        "Please add the migration.",
        attended=Attended(question=_unasked, permission=lambda _request: Allow()),
    )
    assert allowed.status == "completed", f"{allowed.error}{clio.explain()}"
    assert (clio.workspace / "migration.sql").read_text().startswith("alter table")
    assert allowed.refused == [] and allowed.settings["approval"].value == "ask"

    (clio.workspace / "migration.sql").unlink()
    never = threading.Event()
    started = time.monotonic()
    with migrator.session(
        attended=Attended(question=_unasked, permission=lambda _r: never.wait(), timeout=1)
    ) as chat:
        silent = chat.run("Please add the migration.", timeout=120)
    never.set()
    assert silent.status == "completed", f"{silent.error}{clio.explain()}"
    assert time.monotonic() - started < 60
    assert "did not answer within 1 s" in silent.text, clio.explain()
    assert [row["reason"] for row in silent.refused] == ["attended_callback_timeout"]
    assert not (clio.workspace / "migration.sql").exists()


def test_a_question_gets_the_functions_answer(clio: Clio, migrator: Migrator) -> None:
    question = {
        "question": "Which database should I use?",
        "kind": "choice",
        "options": [
            {"label": "Staging", "value": "staging"},
            {"label": "Production", "value": "production"},
        ],
        "allow_freeform": False,
    }
    clio.model.play(
        [
            {"when": {"system": "gave 'Oracle'"}, "reply": {"text": "Then I will choose."}},
            {"when": {"system": "staging", "step": 2}, "reply": {"text": "Using staging."}},
            *tool_turn("which database", "ask_user", question, say="I will ask.", then="Asked."),
        ]
    )
    asked: list[AskedQuestion] = []

    def on_question(question: AskedQuestion) -> str:
        asked.append(question)
        time.sleep(4)  # the agent's turn ends first: its answer brings it another
        return "Staging" if len(asked) == 1 else "Oracle"

    with migrator.session(attended=Attended(question=on_question, permission=_unasked)) as chat:
        result = chat.run("Ask me which database to use.")
        assert result.status == "completed", f"{result.error}{clio.explain()}"
        assert result.text.endswith("Using staging."), f"{result.text}{clio.explain()}"
        assert result.refused == []
        assert asked[0].prompt == "Which database should I use?" and not asked[0].allow_text
        assert [option.value for option in asked[0].options] == ["staging", "production"]

        refused = chat.run("Ask me again which database to use.")
    assert refused.status == "completed", f"{refused.error}{clio.explain()}"
    assert refused.text.endswith("Then I will choose."), f"{refused.text}{clio.explain()}"
    assert [row["reason"] for row in refused.refused] == ["attended_answer_invalid"]
    rows = shared_client(migrator.on).sessions.questions(chat.id)
    assert {row.answered_by for row in rows} == {"script"}, "no person answered these"
    first, latest = sorted(rows, key=lambda row: row.created_at)
    assert (first.status, first.selected_options) == ("answered", ["staging"])
    assert latest.selected_options == [] and "'Oracle'" in latest.answer


def test_the_example_runs_and_is_what_the_website_shows(clio: Clio, tmp_path: Path) -> None:
    source = (REPO / "examples" / "sdk" / "attended.py").read_text(encoding="utf-8")
    pages = REPO / "site" / "src" / "content" / "docs" / "docs" / "python"
    page = (pages / "answer-the-agent.mdx").read_text(encoding="utf-8")
    shown = re.findall(r"```python\n(.*?)```", page, re.DOTALL)
    assert shown and all(block in source for block in shown), "the page shows other code"

    sql = "alter table users add column email text;\n"
    copy = tmp_path / "copy" / "migration.sql"

    def step(number: int, name: str, arguments: dict[str, object]) -> dict[str, object]:
        call = {"name": name, "arguments": arguments}
        return {
            "when": {"user": "email column", "step": number},
            "reply": {"text": f"Step {number}.", "calls": [call]},
        }

    clio.model.play(
        [
            step(0, "write_file", {"path": "migration.sql", "content": sql}),
            step(1, "write_file", {"path": str(copy), "content": sql}),
            step(2, "ask_user", {"question": "Which database is it for?"}),
            {"when": {"after_tool": "ask_user"}, "reply": {"text": "Asked."}},
            {"when": {"system": "staging"}, "reply": {"text": "Written for staging."}},
        ]
    )
    # The example names no server: its default is CLIO's own port, which is this server.
    env = {
        **os.environ,
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
        **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(tmp_path)),  # its folder
    }
    done = subprocess.run(  # noqa: S603 - fixed argv
        [
            sys.executable,
            str(REPO / "examples" / "sdk" / "attended.py"),
            *("--model", f"lm_studio/{MODEL_ID}"),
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
    assert "The agent asks: Which database is it for?" in done.stdout
    assert "Written for staging." in done.stdout
    assert "Refused fs_write_file: This job may only change files" in done.stdout
    assert "answered by this script" in done.stderr
