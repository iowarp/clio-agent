"""Triage a bug report end to end with a CLIO agent defined in this file.

    python triage.py                                   # a built-in demo bug
    python triage.py --repo ~/src/app --issue "..."    # your own repository and report

The script gives the agent the report and nothing else to go by. Afterward it checks the
fix itself, outside the agent. See README.md beside this file.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

from clio import ClaudeCode, Conversation, Provider
from clio.marketplace.default import Standard


class Triage(Standard):
    """A bug triager that reproduces a report, finds its root cause and fixes it with a test."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    conversation = Conversation.coding
    max_turns = 60


REQUEST = "Please deal with this bug report. The tests run with `{tests}`.\n\n{issue}"

DEMO_ISSUE = "parse_duration('1h30m') returns 1800 instead of 5400. Single units like '90s' work."
DEMO_FILES = {
    "durations.py": '''
        """Parse human durations such as '90s', '15m' or '1h30m' into seconds."""
        import re

        UNITS = {"h": 3600, "m": 60, "s": 1}


        def parse_duration(text: str) -> int:
            """Return the total number of seconds in ``text``, summing every part."""
            total = 0
            for amount, unit in re.findall(r"(\\d+)([hms])", text.strip().lower()):
                total = int(amount) * UNITS[unit]
            return total
    ''',
    "test_durations.py": """
        import unittest

        from durations import parse_duration


        class ParseDuration(unittest.TestCase):
            def test_single_units(self):
                self.assertEqual(parse_duration("90s"), 90)
                self.assertEqual(parse_duration("15m"), 900)
                self.assertEqual(parse_duration("2h"), 7200)


        if __name__ == "__main__":
            unittest.main()
    """,
}


def demo_repository() -> Path:
    """A small git repository whose tests pass while the reported bug is real."""

    root = Path(tempfile.mkdtemp(prefix="clio-triage-"))
    for name, body in DEMO_FILES.items():
        (root / name).write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    identity = ["-c", "user.name=demo", "-c", "user.email=demo@example.invalid"]
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "Initial commit"]):
        subprocess.run(["git", *identity, *command], cwd=root, check=True, capture_output=True)
    return root


def check(repo: Path, tests: str, demo: bool) -> bool:
    """Run the tests (and the reported call, for the demo) outside the agent."""

    print(f"\n== Independent check: {tests}")
    suite = subprocess.run(tests, shell=True, cwd=repo, capture_output=True, text=True)
    print((suite.stdout + suite.stderr).strip()[-1500:])
    if not demo:
        return suite.returncode == 0
    probe = "from durations import parse_duration as p; print(p('1h30m'))"
    done = subprocess.run([sys.executable, "-c", probe], cwd=repo, capture_output=True, text=True)
    print(f"parse_duration('1h30m') = {done.stdout.strip()} (expected 5400)")
    return suite.returncode == 0 and done.stdout.strip() == "5400"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, help="repository to triage (default: a demo)")
    parser.add_argument("--issue", help="the bug report's text")
    parser.add_argument("--tests", default="python -m unittest -v", help="the test command")
    parser.add_argument(
        "--model",
        type=Provider.parse,
        metavar="PROVIDER/MODEL",
        help="instead of the class's, e.g. anthropic/claude-sonnet-5-5",
    )
    args = parser.parse_args()
    if bool(args.repo) != bool(args.issue):
        parser.error("--repo and --issue go together (or give neither for the demo)")
    demo = args.repo is None
    repo = demo_repository() if demo else args.repo.expanduser().resolve()
    request = REQUEST.format(issue=args.issue or DEMO_ISSUE, tests=args.tests)
    print(f"Repository: {repo}\n\n{request}\n", flush=True)

    result = Triage.run(request, workspace=repo, model=args.model)

    print(f"\n== Agent report ({result.status})\n{result.text}")
    if result.error:
        print(f"Error: {result.error.message}")
    for change in result.changes:
        print(f"{change.kind}: {change.path} (+{change.lines_added} -{change.lines_removed})")

    fixed = result.completed and check(repo, args.tests, demo)
    cost = result.usage.cost_usd
    print(f"\nVERDICT: {'fixed and verified' if fixed else 'not verified'}", end=" ")
    print(f"(cost {'not reported' if cost is None else f'${cost:.2f}'})")
    return 0 if fixed else 1


if __name__ == "__main__":
    sys.exit(main())
