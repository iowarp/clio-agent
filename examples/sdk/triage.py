"""Triage a bug report end to end with a CLIO agent defined in this file.

    python triage.py                                   # a built-in demo bug
    python triage.py --repo ~/src/app --issue "..."    # your own repository and report

The agent reproduces the bug, finds the root cause, decides whether the behavior is
intended, fixes it, and adds a regression test. The script then checks the fix itself:
it runs the repository's tests (and, for the demo, the reported call) after the agent.
See README.md beside this file.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

from clio import PROVIDER_CLASSES, Agent, ClaudeCode, ClioClient, ClioOptions


# The agent: an identity and the plugins it carries, named by id from CLIO's marketplace.
# The client sends this definition to CLIO, which runs it as script/triage.
class Triage(Agent):
    id = "triage"
    role = "a bug triager that reproduces a report, finds its root cause and fixes it"
    description = "Reproduces a bug report, finds the root cause, fixes it with a test."
    plugins = Agent.plugins + ["workspace", "shell", "web", "delegation"]


# The model: the Claude Code CLI signed in on this machine. Any provider in CLIO works
# the same way, e.g. Anthropic(model="claude-sonnet-5-5") with ANTHROPIC_API_KEY set.
MODEL = ClaudeCode(model="claude-sonnet-5-5")


TASK = """\
Triage this bug report end to end, in this workspace:

{issue}

1. Reproduce it: run the code and show the wrong behavior.
2. Find the root cause in the source, not just the symptom.
3. Decide whether the behavior is intentional (docs, tests, comments). If it is, say so
   and stop without changing code.
4. Otherwise fix it with the smallest change, add a regression test for the report,
   and run the full test suite ({test_command}).
5. Report: reproduction, root cause (file and line), the fix, and the test results.
"""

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
    """A small git repository whose suite passes while the reported bug is real."""

    root = Path(tempfile.mkdtemp(prefix="clio-triage-"))
    for name, body in DEMO_FILES.items():
        (root / name).write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "Initial commit"]):
        subprocess.run(
            ["git", "-c", "user.name=demo", "-c", "user.email=demo@example.invalid", *command],
            cwd=root,
            check=False,
            capture_output=True,
        )
    return root


def check(repo: Path, test_command: str, demo: bool) -> bool:
    """Run the suite (and the reported call, for the demo) outside the agent."""

    print(f"\n== Independent check: {test_command}")
    suite = subprocess.run(test_command, shell=True, cwd=repo, capture_output=True, text=True)
    print((suite.stdout + suite.stderr).strip()[-1500:])
    passed = suite.returncode == 0
    if demo:
        probe = "from durations import parse_duration as p; print(p('1h30m'))"
        out = subprocess.run([sys.executable, "-c", probe], cwd=repo, capture_output=True)
        value = out.stdout.decode().strip()
        print(f"parse_duration('1h30m') = {value} (expected 5400)")
        passed = passed and value == "5400"
    return passed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, help="repository to triage (default: a demo)")
    parser.add_argument("--issue", help="the bug report text")
    parser.add_argument("--tests", default="python -m unittest -v", help="the test command")
    parser.add_argument(
        "--provider", choices=sorted(PROVIDER_CLASSES), metavar="ID", help="instead of MODEL"
    )
    parser.add_argument("--model", help="the provider's model id, with --provider")
    args = parser.parse_args()
    if bool(args.repo) != bool(args.issue):
        parser.error("--repo and --issue go together (or give neither for the demo)")
    if bool(args.provider) != bool(args.model):
        parser.error("--provider and --model go together (or give neither to use MODEL)")

    demo = args.repo is None
    repo = demo_repository() if demo else args.repo.expanduser().resolve()
    issue = DEMO_ISSUE if demo else args.issue
    print(f"Repository: {repo}\nIssue: {issue}\n")

    options = ClioOptions(
        workspace=str(repo),
        agent=Triage,
        provider=PROVIDER_CLASSES[args.provider](model=args.model) if args.provider else MODEL,
        max_turns=60,
    )
    with ClioClient(options=options) as clio:
        result = clio.run(TASK.format(issue=issue, test_command=args.tests))

    print(f"== Agent report ({result.status})\n{result.text}")
    if result.error:
        print(f"Error: {result.error}")
    usage = result.usage or {}
    cost = usage.get("cost_usd")
    models = ", ".join(usage.get("by_model") or {}) or "n/a"
    cost_text = f"${cost:.2f}" if cost is not None else "not reported"
    print(f"\nModel: {models}; tokens: {usage.get('tokens')}; cost: {cost_text}")
    diff = subprocess.run(["git", "diff", "--stat"], cwd=repo, capture_output=True, text=True)
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    print(f"\n== Changed files\n{diff.stdout.strip()}\n{untracked.stdout.strip()}".rstrip())

    fixed = result.status == "completed" and check(repo, args.tests, demo)
    print("\nVERDICT:", "fixed and verified" if fixed else "not verified")
    return 0 if fixed else 1


if __name__ == "__main__":
    sys.exit(main())
