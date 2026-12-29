"""Have CLIO's coder change a Git repository in a checkout of its own.

    python coding_peer.py ~/src/app "Fix the failing duration parser" --check "pytest -q"
    python coding_peer.py ~/src/app "Fix the failing duration parser" --land
    python coding_peer.py ~/src/app "The duration parser fails on '90'. Fix it." --delegate \
        --model claude_code/claude-sonnet-5-5 --coder-model ollama/qwen3

The first two run the coder by itself; ``--land`` puts its committed work on the branch it
started from. ``--delegate`` gives the same request to a general agent that may hand it to
the coder. The run is unattended, so use a repository you trust.

The coder calls its model over HTTP with CLIO's sign-in for that provider, so it needs one
it can use (``openai/...``, ``openrouter/...``, ``lm_studio/...``, ``ollama/...``): not Claude
Code, Codex, or a key sent in a header of its own. ``--model`` is the model of the run. When
a general agent delegates, the coder uses the agent's model unless ``--coder-model`` names
another.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from clio import CodeReport, CodeTask, CommandStatus, LandStrategy, Provider, Status
from clio.marketplace.default import ClioCoder, StandardAgent


class Maintainer(StandardAgent):
    """A maintainer who reviews every change and may hand the coding to the coder."""

    peers = [ClioCoder]


def show(report: CodeReport) -> bool:
    """Print what the coder did, as CLIO observed it; whether each requested check passed."""

    print(report.reply)
    print(f"\nbranch {report.branch}, from {report.base_branch}; checkout {report.worktree_path}")
    for file in report.files:
        print(f"  {file.status:<9} {file.path}  +{file.additions} -{file.deletions}")
    for commit in report.commits:
        print(f"  commit {commit.sha[:8]} {commit.subject}")
    for command in report.commands:
        print(f"  {command.status:<9} exit {command.exit_code}: {command.command[:70]!r}")
    if report.changes_unavailable:
        print(f"  the change could not be read: {report.changes_unavailable}")
        return False
    passed = True
    for check in report.acceptance:
        # The coder may run a check, fix something and run it again: the last run counts.
        # A command with no exit code did not report one, which is not a pass.
        runs = [command for command in report.commands if check in command.command]
        ok = bool(runs) and runs[-1].status is CommandStatus.completed and runs[-1].exit_code == 0
        print(f"  check {check!r}: {'passed' if ok else 'not seen to pass'}")
        passed = passed and ok
    return passed


def alone(args: argparse.Namespace) -> int:
    """Run the coder directly, without an agent that plans the work."""

    task = CodeTask(task=args.task, acceptance=args.check)
    with ClioCoder(workspace=args.repository, model=args.model).session() as chat:
        result = chat.run(task)
        if result.status in (Status.input_required, Status.auth_required):
            print(f"The coder is waiting ({result.status}): {result.text}", file=sys.stderr)
            return 1
        if not result.completed:
            print(f"{result.status}: {result.error.code}: {result.error.message}", file=sys.stderr)
            return 1
        if not show(result.output):
            return 1
        if args.land:
            landing = chat.land(strategy=LandStrategy.squash, message=args.task)
            print(f"\nlanded on {landing.target_branch}: {landing.landed} ({landing.outcome})")
            return 0 if landing.landed else 1
    return 0


def delegated(args: argparse.Namespace) -> int:
    """Give the request to a general agent, which decides whether the coder does it."""

    settings = {"subagent_models": {ClioCoder: args.coder_model}} if args.coder_model else {}
    result = Maintainer.run(args.task, workspace=args.repository, model=args.model, **settings)
    print(result.text)
    for task in result.tasks:
        print(f"  {task.kind}: {task.label} ({task.status})")
    if not result.completed:
        print(f"{result.status}: {result.error.code}: {result.error.message}", file=sys.stderr)
    return 0 if result.completed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repository", type=Path)
    parser.add_argument("task")
    parser.add_argument("--check", action="append", default=[], help="a command that must pass")
    parser.add_argument("--land", action="store_true", help="land the coder's branch")
    parser.add_argument("--delegate", action="store_true", help="ask a general agent instead")
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    parser.add_argument("--coder-model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args(argv)
    return delegated(args) if args.delegate else alone(args)


if __name__ == "__main__":
    raise SystemExit(main())
