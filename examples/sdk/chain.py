"""A chain, LangChain style: three CLIO agents, each step fed the one before.

    python chain.py                          # release notes for a built-in demo repository
    python chain.py --repo ~/src/app --since v2.3

``survey | draft | edit``: the survey agent reads the git history, the writer turns its
findings into release notes, and the editor applies the house style and saves
RELEASE_NOTES.md. The chain is a ``Workflow`` the CLIO server runs as one job, so each
step is a task you can watch, stop or resume in CLIO. The script then checks the notes
itself. See README.md beside this file.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import clio
from clio import Agent, ClaudeCode, Provider, RunResult, Step, TaskSettled, TaskStarted, Workflow
from clio.marketplace.default import shell, workspace


# The chain's links: three agents, defined here and sent to CLIO when the chain runs.
class ReleaseSurveyor(Agent):
    """A release engineer who reads a repository's history and diffs for facts."""

    plugins = [workspace, shell]


class ReleaseWriter(Agent):
    """A technical writer who turns change facts into release notes for users."""


class ReleaseEditor(Agent):
    """An editor who enforces a house style exactly and saves the final text."""

    plugins = [workspace]


MODEL = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine

HOUSE_STYLE = """\
- Sections `## Added`, `## Changed`, `## Fixed`, in that order; omit an empty one.
- One bullet per change, written for users, ending with its short hash in parentheses.
- Leave out changes users cannot notice (refactors, tests, CI, internal docs).
- At most 120 words in all.
"""

# The chain. "$task" is the request below; "$survey" is the survey step's answer.
CHAIN = Workflow(
    steps=[
        Step(
            "survey",
            ReleaseSurveyor,
            input="$task\n\nList every commit in that range with its short hash, what "
            "changed in the diff, and whether a user of the tool would notice it.",
        ),
        Step(
            "draft",
            ReleaseWriter,
            input="Draft release notes for users from these findings:\n\n$survey",
            after=["survey"],
        ),
        Step(
            "edit",
            ReleaseEditor,
            input="Edit these release notes to the house style below and save them as "
            "RELEASE_NOTES.md in the workspace root. Answer with the saved text.\n\n"
            "House style:\n" + HOUSE_STYLE + "\nDraft:\n\n$draft",
            after=["draft"],
        ),
    ]
)

# A tiny repository: v1.0, then a feature, an internal refactor and a fix.
DEMO_HISTORY = [
    ("report.py", "def report(rows):\n    return '\\n'.join(map(str, rows))\n", "v1.0"),
    (
        "report.py",
        "import json\n\n\ndef report(rows, as_json=False):\n"
        "    if as_json:\n        return json.dumps(rows)\n"
        "    return '\\n'.join(map(str, rows))\n",
        "feat: add JSON output to report (as_json=True)",
    ),
    ("formatting.py", "def lines(rows):\n    return '\\n'.join(map(str, rows))\n", None),
    (
        "report.py",
        "import json\n\nfrom formatting import lines\n\n\ndef report(rows, as_json=False):\n"
        "    if as_json:\n        return json.dumps(rows)\n    return lines(rows)\n",
        "refactor: move line formatting into formatting.py",
    ),
    (
        "report.py",
        "import json\n\nfrom formatting import lines\n\n\ndef report(rows, as_json=False):\n"
        "    rows = rows or []\n    if as_json:\n        return json.dumps(rows)\n"
        "    return lines(rows)\n",
        "fix: report(None) returns an empty report instead of raising TypeError",
    ),
]


def git(repo: Path, *args: str) -> str:
    identity = ["-c", "user.name=demo", "-c", "user.email=demo@example.invalid"]
    done = subprocess.run(["git", *identity, *args], cwd=repo, capture_output=True, text=True)
    return done.stdout.strip()


def demo_repository() -> Path:
    root = Path(tempfile.mkdtemp(prefix="clio-chain-"))
    git(root, "init", "-q")
    for name, body, message in DEMO_HISTORY:
        (root / name).write_text(body, encoding="utf-8")
        if message is None:
            continue  # staged with the next commit
        git(root, "add", ".")
        git(root, "commit", "-qm", "Initial release" if message == "v1.0" else message)
        if message == "v1.0":
            git(root, "tag", "v1.0")
    return root


def check(repo: Path, since: str) -> bool:
    """Read RELEASE_NOTES.md against the house style and the real history."""

    notes_path = repo / "RELEASE_NOTES.md"
    if not notes_path.is_file():
        print("RELEASE_NOTES.md was not written")
        return False
    notes = notes_path.read_text(encoding="utf-8")
    words = len(re.findall(r"[A-Za-z0-9_']+", re.sub(r"\(([0-9a-f]{7,})\)", "", notes)))
    results = {f"at most 120 words ({words})": words <= 120}
    for line in git(repo, "log", "--format=%h %s", f"{since}..HEAD").splitlines():
        short, subject = line.split(" ", 1)
        internal = subject.startswith(("refactor", "test", "ci", "chore"))
        cited = short[:7] in notes
        label = f"{'leaves out' if internal else 'cites'} {short} ({subject.split(':')[0]})"
        results[label] = cited != internal
    for label, ok in results.items():
        print(f"{'ok  ' if ok else 'FAIL'} {label}")
    return all(results.values())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, help="repository (default: a demo)")
    parser.add_argument("--since", default="v1.0", help="the last release's tag")
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args()
    repo = args.repo.expanduser().resolve() if args.repo else demo_repository()
    print(f"Repository: {repo}\nChanges since: {args.since}\n")

    model = args.model or MODEL
    os.chdir(repo)  # a client's runs work in the folder the script is in
    task = f"Release notes for the changes in this repository since tag {args.since}."
    # A server started here gets the model's key, if the script gave it one.
    with clio.connect(server_env=model.server_env()) as client:
        for event in client.stream_workflow(CHAIN, task, model=model, max_turns=40):
            if isinstance(event, TaskSettled):
                print(f"  done     {event.label} ({event.status})")
            elif isinstance(event, TaskStarted):
                print(f"  started  {event.label}")
            elif isinstance(event, RunResult):
                result = event

    print(f"\n== Chain result ({result.status})\n{result.text}")
    if result.error:
        print(f"Error: {result.error}")
    cost = (result.usage or {}).get("cost_usd")
    print(f"\nCost: {f'${cost:.2f}' if cost is not None else 'not reported'}")
    print("\n== Independent check: RELEASE_NOTES.md")
    passed = result.status == "completed" and check(repo, args.since)
    print(f"\nVERDICT: {'release notes written to the house style' if passed else 'not done'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
