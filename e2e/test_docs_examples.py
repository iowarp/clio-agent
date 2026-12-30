"""Journeys: the examples of the website's Python pages run as a person runs them.

The scripted model gives the answers, so these prove that each script runs and that its own
check passes, not that a model would do the work. The pages show excerpts of these files
(``scripts/gen_sdk_reference.py --check``). The tests on the page about testing a plugin need no
server.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import MODEL_ID, REPO, Clio, tool_turn

from clio_agent.plugins.examples import EXAMPLES as BUILDER_EXAMPLES

pytestmark = pytest.mark.e2e

EXAMPLES = REPO / "examples" / "sdk"
MODEL = f"lm_studio/{MODEL_ID}"


def run(
    clio: Clio, tmp_path: Path, name: str, *args: str, code: int = 0
) -> subprocess.CompletedProcess[str]:
    """Run an example against ``clio`` (its default server), which must end with ``code``."""

    env = {
        **os.environ,
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
        **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(tmp_path)),  # its demo files
    }
    done = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, str(EXAMPLES / name), *args],
        cwd=clio.root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=400,
        check=False,
    )
    assert done.returncode == code, f"{done.stdout}\n{done.stderr}{clio.explain()}"
    return done


# Boots one real server (clio-core daemon included) before the first run, and uv downloads
# the plugin's server.
@pytest.mark.timeout(900)
def test_a_plugin_of_the_scripts_own_marketplace_gets_its_inputs(
    clio: Clio, tmp_path: Path
) -> None:
    clio.model.play(
        tool_turn(
            "sensor s2",
            "offset",
            {"sensor": "s2"},
            say="Looking up its offset.",
            then="19.40 needs {{tool_result}} added: 20.65 (raw 19.40).",
        )
    )
    done = run(clio, tmp_path, "own_marketplace.py", "--model", MODEL)
    assert "VERDICT: the corrected reading" in done.stdout
    assert "calibration" in done.stdout.partition("Trusted for this run:")[2]
    asked = [r for r in clio.model.requests() if "offset" in r["after_tool"]]
    assert "1.25" in asked[-1]["tool_result"], clio.explain()

    # The fenced plugin can read the demo workspace, not pytest's private parent.
    table = tmp_path / "clio-demo-readings" / "other.csv"
    table.write_text("sensor,offset\ns2,3.5\n", encoding="utf-8")
    run(clio, tmp_path, "own_marketplace.py", "--model", MODEL, "--offsets", str(table))
    asked = [r for r in clio.model.requests() if "offset" in r["after_tool"]]
    assert "3.5" in asked[-1]["tool_result"], clio.explain()


@pytest.mark.timeout(600)
def test_models_are_compared_side_by_side(clio: Clio, tmp_path: Path) -> None:
    clio.model.play([{"when": {"user": "hash table"}, "reply": {"text": "Collisions."}}])
    # The scripted server has one model, so it is asked twice.
    done = run(clio, tmp_path, "compare_models.py", MODEL, MODEL, "--effort", "high")
    assert done.stdout.count(f"== {MODEL}, effort high") == 2
    assert done.stdout.count("Collisions.") == 2


@pytest.mark.timeout(600)
def test_a_conversation_is_followed_steered_and_taken_back(clio: Clio, tmp_path: Path) -> None:
    note = "Exports finish.\nThe --fast flag is gone.\n"
    shorten: list[dict[str, Any]] = tool_turn(
        "half as long",
        "write_file",
        {"path": "NOTE.md", "content": "The --fast flag is gone.\n"},
        say="Shortening it.",
        then="Shorter now.",
    )
    shorten[0]["reply"]["delay_s"] = 3  # the script steers meanwhile
    clio.model.play(
        [
            *shorten[:3],
            {"when": {"user": "--fast flag"}, "reply": {"text": "Kept that line."}},
            *tool_turn(
                "release note for the attached",
                "write_file",
                {"path": "NOTE.md", "content": note},
                say="Writing it.",
                then="Written.",
            ),
        ]
    )
    done = run(clio, tmp_path, "conversation.py", "--model", MODEL)
    assert "[fs_write_file]" in done.stdout and "Writing it." in done.stdout
    assert "Kept that line." in done.stdout, f"{done.stdout}{clio.explain()}"
    assert "VERDICT: the first note is back" in done.stdout
    (folder,) = tmp_path.glob("clio-note-*")
    assert (folder / "NOTE.md").read_text(encoding="utf-8") == note
    assert "Written." in (folder / "conversation.html").read_text(encoding="utf-8")


@pytest.mark.timeout(600)
def test_the_data_example_reads_its_folder_and_lists_the_sites(clio: Clio, tmp_path: Path) -> None:
    code = (
        "status = await tools.call('connected_data_status')\n"
        "source = next(s for s in status['sources'] if s['label'] == 'rain')\n"
        "where = {'source_id': source['id'], 'path': 'payette.csv'}\n"
        "file = await tools.call('connected_data_open', **where)\n"
        "print(await tools.call('workspace_resource_read', resource_id=file['resource_id']))\n"
    )
    clio.model.play(
        tool_turn(
            "wettest day",
            "run_python",
            {"code": code},
            say="Reading the files.",
            then="Payette, on 2024-06-03.",
        )
    )
    done = run(clio, tmp_path, "survey_data.py", "--model", MODEL)
    assert "VERDICT: answered from the data" in done.stdout and "sites: none" in done.stdout
    read = [r["tool_result"] for r in clio.model.requests() if r["after_tool"] == "run_python"]
    assert "2024-06-03,12.6" in read[-1], clio.explain()


@pytest.mark.timeout(600)
def test_the_nightly_job_says_who_has_to_act(clio: Clio, tmp_path: Path) -> None:
    folder = str(clio.workspace)
    clio.model.play(
        tool_turn("last day", "read_file", {"path": "x"}, say="Reading.", then="Quiet day.")
    )
    done = run(clio, tmp_path, "nightly_job.py", folder, "--model", MODEL)
    assert "Quiet day." in done.stdout

    job = ("nightly_job.py", folder, "--model")
    stopped = run(clio, tmp_path, *job, MODEL, "--turns", "1", code=1)
    assert "failed (run_limit_reached): The run reached its max_turns limit" in stopped.stderr
    unset = run(clio, tmp_path, *job, "openrouter/some/model", code=2)
    assert "cannot run on this machine yet" in unset.stderr
    assert "openrouter/some/model: no API key" in unset.stderr


@pytest.mark.timeout(120)
def test_the_tests_of_a_plugin_pass_as_the_page_shows_them(tmp_path: Path) -> None:
    shutil.copy(REPO / "examples" / "plugins" / "test_plugins.py", tmp_path)
    shutil.copy(BUILDER_EXAMPLES / "ask_first.py", tmp_path)
    shutil.copytree(BUILDER_EXAMPLES / "notes-tab", tmp_path / "notes-tab")
    done = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_plugins.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=100,
        check=False,
    )
    assert done.returncode == 0 and "3 passed" in done.stdout, f"{done.stdout}\n{done.stderr}"
