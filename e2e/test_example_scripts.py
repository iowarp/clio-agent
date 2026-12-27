"""Journey: ``examples/sdk/chain.py`` and ``graph.py`` run as a person runs them.

The scripted model gives each agent's answer, so these prove that the scripts' agents,
steps and nodes run and pass their own checks, not that a model would do the work.
"""

from __future__ import annotations

import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import MODEL_ID, REPO, Clio, tool_turn

pytestmark = pytest.mark.e2e

EXAMPLES = REPO / "examples" / "sdk"


def _run(clio: Clio, tmp_path: Path, name: str, *args: str) -> str:
    """Run an example against ``clio`` (its default server) and return what it printed."""

    env = {
        **os.environ,
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
        **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(tmp_path)),  # its demo repository
    }
    done = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, str(EXAMPLES / name), "--model", f"lm_studio/{MODEL_ID}", *args],
        cwd=clio.root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}{clio.explain()}"
    assert done.stderr.count("the CLIO server at") == 1, done.stderr  # five agents, one server
    return done.stdout


def _as_step(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``rules`` for a workflow step, whose input the model gets as instructions."""

    for rule in rules:
        if "user" in rule["when"]:
            rule["when"]["system"] = rule["when"].pop("user")
    return rules


# Boots one real server (clio-core daemon included) before the first run.
@pytest.mark.timeout(600)
def test_the_chain_example_writes_release_notes(clio: Clio, tmp_path: Path) -> None:
    example = runpy.run_path(str(EXAMPLES / "chain.py"))
    repo = example["demo_repository"]()
    try:
        log = example["git"](repo, "log", "--format=%h %s", "v1.0..HEAD").splitlines()
        cited = [line.split()[0] for line in log if "refactor" not in line]
        notes = "".join(f"- A change people notice ({short})\n" for short in cited)
        clio.model.play(
            [
                {"when": {"system": "List every commit"}, "reply": {"text": "FINDINGS"}},
                {"when": {"system": "from these findings:"}, "reply": {"text": "DRAFT"}},
                *_as_step(
                    tool_turn(
                        "Edit these release notes",
                        "write_file",
                        {"path": "RELEASE_NOTES.md", "content": notes},
                        say="Saving.",
                        then="Saved.",
                    )
                ),
            ]
        )
        printed = _run(clio, tmp_path, "chain.py", "--repo", str(repo))
    finally:
        shutil.rmtree(repo, ignore_errors=True)
    assert "done     edit (completed)" in printed
    assert "VERDICT: release notes written to the house style" in printed


def _submits(answer: str, output: dict[str, Any]) -> dict[str, Any]:
    """A scripted reply that hands back a typed result."""

    return {"calls": [{"name": "submit", "arguments": {"answer": answer, "output": output}}]}


@pytest.mark.timeout(600)
def test_the_graph_example_fixes_its_bug(clio: Clio, tmp_path: Path) -> None:
    clio.model.play(
        [
            {
                "when": {"user": "Classify this request"},
                "reply": _submits("A bug.", {"kind": "bug", "reason": "wrong counts"}),
            },
            {"when": {"user": "Reproduce it"}, "reply": {"text": "It splits on nothing."}},
            {
                "when": {"user": "The request was"},
                "reply": _submits("Approved.", {"approved": True, "issues": []}),
            },
            *tool_turn(
                "Fix the root cause",
                "edit_file",
                {
                    "path": "textstats.py",
                    "old_string": """re.split(r"[^\\w'-]+", text.strip())""",
                    "new_string": """re.findall(r"[\\w'-]+", text)""",
                },
                say="Counting the runs.",
                then="Fixed.",
            ),
        ]
    )
    printed = _run(clio, tmp_path, "graph.py", "--demo", "bug")
    assert "classify -> reproduce -> fix -> review -> END" in printed
    assert "VERDICT: done and checked" in printed
