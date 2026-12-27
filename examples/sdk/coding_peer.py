"""Ask the installed coding peer to work in an isolated checkout of a Git repository.

    python coding_peer.py ~/src/app "Fix the failing duration parser" --check "pytest -q"

Choose a supported model in CLIO and sign in there if required. CLIO Coder calls the
provider directly using that sign-in. This runs unattended. Use a repository you trust.
The report lists what actually ran. An acceptance request alone does not mean a check passed.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from clio import CodeReport, CodeTask, Provider
from clio.marketplace.default import ClioCoder, Standard, coding


class Maintainer(Standard):
    """A general agent that can also delegate a task to coder."""

    plugins = [coding]


def main() -> int:
    """Run the peer directly, without a planning agent."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("task")
    parser.add_argument("--check", action="append", default=[])
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args()
    task = CodeTask(task=args.task, acceptance=args.check)
    with ClioCoder(workspace=args.repository, model=args.model).session() as chat:
        result = chat.run(task)
        if not result.completed:
            print(result.error or result.status)
            return 1
        report: CodeReport = result.output
        print(report.reply, report.link, report.worktree_path, sep="\n")
        for command in report.commands:
            print(command.command, command.status, command.exit_code)
        if report.changes_unavailable:
            print(report.changes_unavailable)
            return 1
        print(report.diff)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
