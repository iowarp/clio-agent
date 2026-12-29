"""Journey: an agent without plugins answers like a chat model.

``BareboneAgent`` carries none of CLIO's plugins, ``core`` included, so what the model is asked
holds its role, the person's text and nothing else, and one model call is the whole run.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from typing import Any

import pytest
from conftest import MODEL_ID, REPO, Clio

from clio import LMStudio
from clio.deploy import Remote, shared_client
from clio.marketplace.default import BareboneAgent

pytestmark = pytest.mark.e2e


class Raw(BareboneAgent):
    role = ""


@pytest.fixture
def target(clio: Clio) -> Iterator[Remote]:
    target = Remote(clio.url, token=clio.token)
    yield target
    shared_client(target).close()


def _asked(clio: Clio, text: str) -> list[dict[str, Any]]:
    """Every request the model got that mentions ``text``."""
    return [row for row in clio.model.requests() if text in str(row)]


# Boots one real server (clio-core daemon included) before the first run.
@pytest.mark.timeout(600)
def test_the_model_gets_the_role_the_question_and_nothing_else(clio: Clio, target: Remote) -> None:
    clio.model.play([{"when": {"user": "landlock"}, "reply": {"text": "It confines a process."}}])
    for agent, question, system in (
        (BareboneAgent, "What is Landlock for?", f"You are BareboneAgent, {BareboneAgent.role}."),
        (Raw, "Why use Landlock?", None),
    ):
        configured = agent(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace)
        result = configured.run(question)

        assert result.status == "completed", f"{result.error}{clio.explain()}"
        assert result.text == "It confines a process."
        (request,) = _asked(clio, question)  # one model call
        said = [] if system is None else [("system", system)]
        assert request["messages"] == [*said, ("user", question)], clio.explain()
        assert request["offered"] == []

        ref = clio.get(f"/v1/sessions/{result.session_id}/agent")["resolution"]
        assert ref["plugins"] == ref["tools"] == []
        transcript = shared_client(target).messages.list(result.session_id)
        kinds = {part.type for message in transcript for part in message.parts}
        assert "injection" not in kinds, clio.explain()

    # A conversation goes on the same way: only what was said is sent.
    with Raw(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace).session() as chat:
        chat.run("First about Landlock.")
        chat.run("And again, Landlock?")
    (request,) = _asked(clio, "And again, Landlock?")
    assert request["messages"] == [
        ("user", "First about Landlock."),
        ("assistant", "It confines a process."),
        ("user", "And again, Landlock?"),
    ]


@pytest.mark.timeout(600)
def test_the_barebone_example_runs_and_is_what_the_website_shows(clio: Clio) -> None:
    script = REPO / "examples" / "sdk" / "barebone.py"
    page = REPO / "site" / "src" / "content" / "docs" / "docs" / "python" / "define-an-agent.mdx"
    shown = re.findall(r"```python\n(.*?)```", page.read_text(encoding="utf-8"), re.DOTALL)
    source = script.read_text(encoding="utf-8")
    assert shown and all(block in source for block in shown), "the page shows other code"

    clio.model.play([{"when": {"user": "why is"}, "reply": {"text": "It scatters."}}])
    env = {
        **os.environ,
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
    }
    argv = [sys.executable, str(script), "Why is the sky blue?", "--raw"]
    done = subprocess.run(  # noqa: S603 - fixed argv
        [*argv, "--model", f"lm_studio/{MODEL_ID}"],
        cwd=clio.workspace,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}{clio.explain()}"
    assert done.stdout.strip() == "It scatters."
