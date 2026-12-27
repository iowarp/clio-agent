"""Journey: the README's quick start runs, pasted into an empty folder.

The script names the signed-in Claude Code CLI as its model. The journey puts the scripted
model in that name's place and runs the rest as it is, so it shows that the script works, not
how a real model answers.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

import pytest
from conftest import MODEL_ID, REPO, Clio

pytestmark = pytest.mark.e2e

RUN = f"""\
import runpy, clio
clio.ClaudeCode = lambda _model: clio.LMStudio({MODEL_ID!r})
runpy.run_path("quickstart.py", run_name="__main__")
"""


# Boots one real server (clio-core daemon included) before the first run.
@pytest.mark.timeout(600)
def test_the_quick_start_runs_and_is_what_the_readme_and_the_website_show(clio: Clio) -> None:
    source = (REPO / "examples" / "sdk" / "quickstart.py").read_text(encoding="utf-8")
    script = source.split('"""\n\n', 1)[1]  # without its docstring, as the README shows it
    page = REPO / "site" / "src" / "content" / "docs" / "docs" / "python" / "coming-from.mdx"
    for shown in (REPO / "README.md", page):
        blocks = re.findall(r"```python\n(.*?)```", shown.read_text(encoding="utf-8"), re.DOTALL)
        assert blocks == [script], f"{shown.name} shows other code"

    ask = "how far did each river"
    levels = {"boise": 0.8, "payette": -0.2}
    calls = [{"name": "gauge_levels", "arguments": {"river": river}} for river in levels]
    answer = {"answer": "The Boise rose and the Payette fell.", "output": levels}
    clio.model.play(
        [
            {"when": {"user": ask, "step": 0}, "reply": {"calls": calls}},
            {
                "when": {"after_tool": "gauge_levels"},
                "reply": {"calls": [{"name": "submit", "arguments": answer}]},
            },
        ]
    )
    folder = clio.root / "empty"
    folder.mkdir()
    (folder / "quickstart.py").write_text(script, encoding="utf-8")
    # The script names no server: its default is CLIO's own port, which is this server.
    env = {
        **os.environ,
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
    }
    done = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", RUN],
        cwd=folder,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}{clio.explain()}"
    assert done.stdout.splitlines() == [answer["answer"], str(levels)], clio.explain()
    read = next(r for r in clio.model.requests() if r["after_tool"] == "gauge_levels")
    assert "1.6" in read["tool_result"], clio.explain()  # the script's own function answered
