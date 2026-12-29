"""Journey: a script asks for a result in its own type and gets it, corrected on the way.

The model is scripted, so this proves the mechanism (what the agent is told, how often it may
try again, how the run ends), never that a real model fills a type in well. The last case runs
``examples/sdk/typed_result.py`` itself, whose code the website's Results page shows.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from typing import Any, Literal

import pytest
from conftest import MODEL_ID, REPO, Clio
from pydantic import BaseModel

from clio import LMStudio
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent

pytestmark = pytest.mark.e2e


class Place(BaseModel):
    file: str
    line: int


class Report(BaseModel):
    """What was found out about a bug report."""

    places: list[Place]
    severity: Literal["low", "medium", "high"]
    tests_passed: bool = False


class Triage(StandardAgent):
    """A bug triager."""

    output_schema = Report


# One connection for the module: a new one asks the server whether it answers within 2 s,
# and a busy machine's server can stall for longer right after its first run.
@pytest.fixture(scope="module")
def triage(clio: Clio) -> Iterator[Triage]:
    target = Remote(clio.url, token=clio.token)
    model = LMStudio(MODEL_ID)
    with Triage(on=target, model=model, workspace=clio.workspace, banner=False) as agent:
        yield agent
    shared_client(target).close()


def _submit(line: Any, answer: str) -> dict[str, Any]:
    output = {"places": [{"file": "a.py", "line": line}], "severity": "high"}
    return {"calls": [{"name": "submit", "arguments": {"answer": answer, "output": output}}]}


# Boots one real server (clio-core daemon included) before the first run.
@pytest.mark.timeout(600)
def test_an_invalid_output_is_corrected_in_the_agents_loop(clio: Clio, triage: Triage) -> None:
    clio.model.play(
        [
            {"when": {"user": "crash", "step": 0}, "reply": _submit("forty", "It is line 40.")},
            {"when": {"after_tool": "submit"}, "reply": _submit(40, "It is line 40.")},
        ]
    )
    result = triage.run("Find the crash.")

    assert result.status == "completed", f"{result.error}{clio.explain()}"
    assert result.output == Report(places=[Place(file="a.py", line=40)], severity="high")
    assert result.text.endswith("It is line 40."), clio.explain()
    final = shared_client(triage.on).messages.get(result.session_id, result.message_id)
    assert final.metadata["output"]["corrections"] == 1
    told = next(r for r in clio.model.requests() if r["after_tool"] == "submit")
    assert "places.0.line: 'forty' is not of type 'integer'" in told["tool_result"]


@pytest.mark.timeout(600)
def test_an_agent_that_never_gives_a_valid_output_fails_after_the_retries(
    clio: Clio, triage: Triage
) -> None:
    # Prose only: it is sent back. Then an invalid submit, corrected with another: the limit.
    clio.model.play(
        [
            {"when": {"user": "crash", "step": 0}, "reply": {"text": "It is line 40."}},
            {"when": {}, "reply": _submit("forty", "Still line 40.")},
        ]
    )
    earlier = len(clio.model.requests())
    result = triage.run("Find the crash.", output_retries=2)

    assert result.status == "failed", clio.explain()
    assert result.error is not None and result.error.code == "output_schema_unmet"
    assert result.error.details["retries"] == 2
    (last,) = result.error.details["last_errors"]
    assert (last["loc"], last["input"]) == (["places", 0, "line"], "forty")
    assert "Still line 40." in result.text, clio.explain()
    # The first was a turn sent back, the second a call's result in the agent's loop.
    (sent_back,) = result.trace("output.correction.requested")
    assert sent_back.payload["correction"] == 1
    asked = [r for r in clio.model.requests()[earlier:] if "submit" in r["offered"]]
    assert len(asked) == 3, clio.explain()  # the first try and two corrections, no other call


@pytest.mark.timeout(600)
def test_the_typed_result_example_runs_and_is_what_the_website_shows(
    clio: Clio, tmp_path: Any
) -> None:
    source = (REPO / "examples" / "sdk" / "typed_result.py").read_text(encoding="utf-8")
    page = REPO / "site" / "src" / "content" / "docs" / "docs" / "python" / "results.mdx"
    shown = re.findall(r"```python\n(.*?)```", page.read_text(encoding="utf-8"), re.DOTALL)
    assert shown and all(block in source for block in shown), "the page shows other code"

    report = {
        "reproduced": True,
        "root_cause": "the loop overwrites the total",
        "file": "durations.py",
        "line": 10,
        "severity": "high",
    }
    functions = ["parse_duration"]
    clio.model.play(
        [
            {
                "when": {"user": asked},
                "reply": {
                    "calls": [{"name": "submit", "arguments": {"answer": "Done.", "output": value}}]
                },
            }
            for asked, value in (("cause of this bug", report), ("which functions", functions))
        ]
    )
    env = {
        **os.environ,
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
        **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(tmp_path)),
    }
    done = subprocess.run(  # noqa: S603 - fixed argv
        [
            sys.executable,
            str(REPO / "examples" / "sdk" / "typed_result.py"),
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
    assert "durations.py:10 (high) the loop overwrites the total" in done.stdout
    assert "functions: parse_duration" in done.stdout
    assert "VERDICT: the right line" in done.stdout
