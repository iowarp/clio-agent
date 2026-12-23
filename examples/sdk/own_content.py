"""Give an agent its own instructions, a skill, an MCP server and a subagent.

    python own_content.py                                        # writes up a demo run
    python own_content.py --model anthropic/claude-sonnet-5-5    # on another model

Everything the agent brings is beside this file: ``lab_report/`` is the skill and
``stats_server/`` the MCP server, which needs uv. The script asks for a write-up without
naming either, then checks the report's numbers itself.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import tempfile
from pathlib import Path

import lab_report  # ./lab_report/SKILL.md

from clio import ClaudeCode, Prefers, Provider, Subagent
from clio.marketplace.default import Standard, workspace
from clio.mcp_server import McpServer, PluginRoot

stats = McpServer.stdio(
    "stats",
    command="uv",
    args=["run", "--script", PluginRoot / "stats_server/main.py"],
    files=["stats_server/"],  # shipped with the agent
    tools=["describe", "histogram"],  # the agent gets these two, and no others
    start_timeout=300,  # the first start downloads the server's packages
)

checker = Subagent(
    "report-checker",
    prompt="You check a run's report against its data. Say what is wrong, with the numbers.",
    description="Checks a finished report against the data it describes.",
    plugins=[workspace],
    effects="read",  # it reads, and cannot write
    prefers=Prefers(effort="high"),
)


class Reporter(Standard):
    """A lab assistant that writes up instrument runs."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    instructions = """
        You write for the people who ran the instrument. They know the method, so report
        what the run shows and nothing about how instruments work.
    """
    skills = [lab_report]
    mcp = [stats]
    subagents = [checker]


READINGS = [20.113, 20.127, 20.098, 20.131, 20.104, 20.119, 20.122, 20.109, 20.115, 20.126]


def demo_run(within: Path | None = None) -> Path:
    """A new folder with one run in it."""

    folder = Path(tempfile.mkdtemp(prefix="clio-run-", dir=within))
    rows = [f"{i},{value}" for i, value in enumerate(READINGS)]
    (folder / "run42.csv").write_text("\n".join(["index,kelvin", *rows]) + "\n", encoding="utf-8")
    return folder


def check(folder: Path) -> bool:
    """Whether the report has the lab's headings and the right numbers."""

    report = folder / "report.md"
    if not report.is_file():
        print("There is no report.md.")
        return False
    text = report.read_text(encoding="utf-8")
    mean, spread = statistics.fmean(READINGS), statistics.stdev(READINGS)
    wanted = ["## Readings", "## Outliers", "## What it means", f"{mean:.3f}", f"{spread:.3f}"]
    missing = [item for item in wanted if item not in text]
    print(f"\n== {report}\n{text}\nMissing: {', '.join(missing) or 'nothing'}")
    return not missing


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args()
    folder = demo_run()

    result = Reporter.run("Please write up run42.csv.", workspace=folder, model=args.model)

    print(f"\n== Agent ({result.status})\n{result.text}")
    if result.error:
        print(f"Error: {result.error.message}")
    done = result.status == "completed" and check(folder)
    print(f"\nVERDICT: {'written up, numbers correct' if done else 'not verified'}")
    return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main())
