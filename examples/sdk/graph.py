"""A graph, LangGraph style: route a request, branch, review in parallel, loop.

    python graph.py                 # a bug report       -> reproduce, fix, review, ...
    python graph.py --demo feature  # a feature request  -> design, build, review, ...
    python graph.py --demo question # a question         -> answer, END
    python graph.py --request "..." # your own request, on the demo repository

                         +-> reproduce -> fix ---+
    request -> classify -+-> design -> build ----+-> review: spec || code -+-> END
                         +-> answer -> END       ^                         | issues
                                                 +-------- revise <--------+

A chain runs the same steps every time. Here the path depends on the request and on
what the reviewers find: the classifier picks one of three branches, the two reviewers
run at the same time and their verdicts are joined, and the code goes back for revision
until both approve or the rounds run out. The graph and its state live in this script;
each node is a CLIO agent run. Afterward, the script checks the result itself, outside
the agents. See README.md beside this file.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import textwrap
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from clio import Agent, ClaudeCode, ClioClient, ClioOptions, Provider, RunResult, RunSession


# The agents behind the nodes, defined here and sent to CLIO when first used.
class Classifier(Agent):
    id = "graph-classifier"
    role = "a triage lead who sorts incoming requests into bug, feature or question"


class Developer(Agent):
    id = "graph-developer"
    role = "a Python developer who changes code only as far as a request needs, with tests"
    plugins = Agent.plugins + ["workspace", "shell"]


class Explainer(Agent):
    id = "graph-explainer"
    role = "an engineer who answers questions about a codebase from its source"
    plugins = Agent.plugins + ["workspace", "shell"]


class SpecReviewer(Agent):
    id = "graph-spec-reviewer"
    role = "a tester who checks that code does exactly what a request asks, with own checks"
    plugins = Agent.plugins + ["workspace", "shell"]


class CodeReviewer(Agent):
    id = "graph-code-reviewer"
    role = "a code reviewer who checks a diff for scope, tests and clarity"
    plugins = Agent.plugins + ["workspace", "shell"]


MODEL = ClaudeCode(model="claude-sonnet-5-5")
END = "END"
# Both reviewers judge by the same yardstick, so their verdicts can agree.
YARDSTICK = (
    "Judge only against the request and the docstrings of the code it touches. Behavior "
    "neither of them settles is a note for your answer, not an issue. "
)
VERDICT_LINE = (
    'End your answer with one line of JSON: {"approved": true or false, "issues": '
    '["each problem, with the input, the expected and the actual result"]}.'
)


# The graph's state: what every node reads and updates.
@dataclass
class State:
    request: str
    kind: str = ""
    round: int = 0
    approved: bool = False
    issues: list[str] = field(default_factory=list)
    answer: str = ""
    path: list[str] = field(default_factory=list)
    cost_usd: float = 0.0


@dataclass
class Runtime:
    """What the nodes call: the client, and the developer's own conversation."""

    clio: ClioClient
    max_rounds: int
    _developer: RunSession | None = None

    @property
    def developer(self) -> RunSession:
        """One conversation for every developer node, so a revision sees earlier work."""
        if self._developer is None:
            self._developer = self.clio.session(agent=Developer, title="developer")
        return self._developer


# The nodes. Each runs one CLIO agent (review runs two at once) and updates the state.
def classify(state: State, rt: Runtime) -> None:
    result = spend(
        state,
        rt.clio.run(
            f"Classify this request:\n\n{state.request}\n\n"
            "A bug: existing code misbehaves. A feature: new behavior is wanted. A question: "
            'the person wants an explanation, no change. Answer with one line of JSON: {"kind": '
            '"bug" or "feature" or "question", "reason": "one sentence"}.',
            agent=Classifier,
        ),
    )
    found = last_json(result.text, "kind")
    state.kind = str(found.get("kind", "")) if found else ""
    print(f"           kind: {state.kind or 'unclear'} ({(found or {}).get('reason', '')})")


def reproduce(state: State, rt: Runtime) -> None:
    spend(
        state,
        rt.developer.run(
            f"Bug report:\n\n{state.request}\n\nReproduce it: run the code and show the wrong "
            "behavior. Find the root cause. Do not change anything yet."
        ),
    )


def fix(state: State, rt: Runtime) -> None:
    spend(
        state,
        rt.developer.run(
            "Fix the root cause with the smallest change, add a regression test for the report, "
            "and run `python -m unittest -v`."
        ),
    )


def design(state: State, rt: Runtime) -> None:
    spend(
        state,
        rt.developer.run(
            f"Feature request:\n\n{state.request}\n\nRead the code and design it: the signature, "
            "the behavior for edge cases, where it goes. Do not write code yet."
        ),
    )


def build(state: State, rt: Runtime) -> None:
    spend(
        state,
        rt.developer.run(
            "Implement your design with tests for it, and run `python -m unittest -v`."
        ),
    )


def answer(state: State, rt: Runtime) -> None:
    result = spend(
        state,
        rt.clio.run(
            f"Answer this question about the code in this workspace, citing file and line. "
            f"Do not change any file.\n\n{state.request}",
            agent=Explainer,
        ),
    )
    state.answer = result.text


def review(state: State, rt: Runtime) -> None:
    """Fan out to two reviewers at once, then join their verdicts."""

    state.round += 1
    asks = {
        "spec": (
            SpecReviewer,
            (
                f"The request was:\n\n{state.request}\n\nCheck that the code now does exactly "
                "that, including edge cases. Do not edit the code or its tests: write your own "
                "checks in .review/ and run them. " + YARDSTICK + VERDICT_LINE
            ),
        ),
        "code": (
            CodeReviewer,
            (
                f"The request was:\n\n{state.request}\n\nReview the change (`git diff` and new "
                "files, ignoring .review/): it changes only what the request needs, a test "
                "covers it, and `python -m unittest -v` passes. Do not edit anything. "
                + YARDSTICK
                + VERDICT_LINE
            ),
        ),
    }
    with ThreadPoolExecutor(max_workers=len(asks)) as pool:
        running = {
            name: pool.submit(rt.clio.run, prompt, agent=agent)
            for name, (agent, prompt) in asks.items()
        }
        results = {name: spend(state, future.result()) for name, future in running.items()}
    state.approved, state.issues = True, []
    for name, result in results.items():
        approved, issues = verdict(result.text)
        state.approved = state.approved and approved
        state.issues += [f"[{name}] {issue}" for issue in issues]
        print(f"           {name} review: {'approved' if approved else f'{len(issues)} issue(s)'}")
    for issue in state.issues:
        print(f"             - {issue[:160]}")


def revise(state: State, rt: Runtime) -> None:
    issues = "\n".join(f"- {issue}" for issue in state.issues)
    spend(
        state,
        rt.developer.run(
            f"The reviewers found these problems. Fix each one, add a test for it, and run "
            f"the suite again.\n\n{issues}"
        ),
    )


# The edges: fixed ones name the next node; a function is a conditional edge.
def by_kind(state: State, rt: Runtime) -> str:
    return {"bug": "reproduce", "feature": "design", "question": "answer"}.get(state.kind, END)


def after_review(state: State, rt: Runtime) -> str:
    if state.approved or state.round >= rt.max_rounds:
        return END
    return "revise"


NODES = {
    "classify": classify,
    "reproduce": reproduce,
    "fix": fix,
    "design": design,
    "build": build,
    "answer": answer,
    "review": review,
    "revise": revise,
}
EDGES = {
    "classify": by_kind,
    "reproduce": "fix",
    "fix": "review",
    "design": "build",
    "build": "review",
    "answer": END,
    "review": after_review,
    "revise": "review",
}


def run_graph(state: State, rt: Runtime, start: str = "classify") -> State:
    node = start
    while node != END:
        print(f"  node     {node}")
        state.path.append(node)
        NODES[node](state, rt)
        edge = EDGES[node]
        node = edge(state, rt) if callable(edge) else edge
    state.path.append(END)
    return state


def last_json(text: str, key: str) -> dict | None:
    """The last one-line JSON object in ``text`` that has ``key``."""

    for match in reversed(re.findall(r"\{[^{}]*\"" + key + r"\"[^{}]*\}", text)):
        try:
            return json.loads(match)
        except json.JSONDecodeError:
            continue
    return None


def verdict(text: str) -> tuple[bool, list[str]]:
    """A reviewer's closing JSON line; a review without one is not an approval."""

    found = last_json(text, "approved")
    if found is None:
        return False, ["The review ended without a verdict line; review again and end with one."]
    return found.get("approved") is True, [str(issue) for issue in found.get("issues") or []]


def spend(state: State, result: RunResult) -> RunResult:
    state.cost_usd += float((result.usage or {}).get("cost_usd") or 0.0)
    if result.status != "completed":
        raise RuntimeError(f"{state.path[-1]} did not complete: {result.error}")
    return result


# The demo repository and the three demo requests.
TEXTSTATS = '''
    """Small text statistics."""
    import re


    def count_words(text: str) -> int:
        """The number of words in ``text``: runs of letters, digits, ' and -."""
        return len(re.split(r"[^\\w'-]+", text.strip()))
'''
TESTS = """
    import unittest

    from textstats import count_words


    class CountWords(unittest.TestCase):
        def test_plain_words(self):
            self.assertEqual(count_words("hello big world"), 3)


    if __name__ == "__main__":
        unittest.main()
"""
IGNORED = """
    __pycache__/
    .review/
"""
DEMOS = {
    "bug": "count_words('') returns 1, and count_words('Done.') returns 2. Both look wrong.",
    "feature": "Add top_words(text, n) to textstats: the n most common words, lowercased, as "
    "(word, count) pairs, most common first and ties in alphabetical order.",
    "question": "How does count_words decide what a word is? Is 'well-known' one word or two?",
}
# Checks the agents never see, per branch: each is (call, expected result).
CHECKS = {
    "bug": [
        ("count_words('')", 0),
        ("count_words('Done.')", 1),
        ("count_words('  Wait... what?  ')", 2),
        ("count_words('hello big world')", 3),
    ],
    "feature": [
        ("top_words('b a B c a b', 2)", [("b", 3), ("a", 2)]),
        ("top_words('x y z', 2)", [("x", 1), ("y", 1)]),
        ("top_words('', 3)", []),
    ],
}


def demo_repository() -> Path:
    root = Path(tempfile.mkdtemp(prefix="clio-graph-"))
    files = {"textstats.py": TEXTSTATS, "test_textstats.py": TESTS, ".gitignore": IGNORED}
    for name, body in files.items():
        (root / name).write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "textstats"]):
        identity = ["-c", "user.name=demo", "-c", "user.email=demo@example.invalid"]
        subprocess.run(["git", *identity, *command], cwd=root, capture_output=True)
    return root


def check(repo: Path, state: State) -> bool:
    print(f"\n== Independent check ({state.kind or 'no branch'})")
    if state.kind == "question":
        changed = subprocess.run(
            ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True
        ).stdout.strip()
        print(f"{'ok  ' if not changed else 'FAIL'} no file changed")
        print(f"{'ok  ' if state.answer.strip() else 'FAIL'} an answer was given")
        return not changed and bool(state.answer.strip())
    passed = state.kind in CHECKS
    for call, expected in CHECKS.get(state.kind, []):
        probe = f"from textstats import *; print(repr({call}))"
        done = subprocess.run(
            [sys.executable, "-c", probe], cwd=repo, capture_output=True, text=True
        )
        actual = done.stdout.strip() or "".join(done.stderr.strip().splitlines()[-1:])
        ok = actual == repr(expected)
        passed = passed and ok
        print(f"{'ok  ' if ok else 'FAIL'} {call} -> {actual} (expected {expected!r})")
    suite = subprocess.run(
        [sys.executable, "-m", "unittest", "-q"], cwd=repo, capture_output=True, text=True
    )
    print(f"{'ok  ' if suite.returncode == 0 else 'FAIL'} the repository's own tests pass")
    return passed and suite.returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--demo", choices=sorted(DEMOS), default="bug")
    parser.add_argument("--request", help="your own request, instead of a demo one")
    parser.add_argument("--rounds", type=int, default=3, help="most review rounds")
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args()
    repo = demo_repository()
    request = args.request or DEMOS[args.demo]
    print(__doc__.split("\n\n")[2])
    print(f"Repository: {repo}\nRequest: {request}\n")

    options = ClioOptions(workspace=str(repo), provider=args.model or MODEL, max_turns=40)
    with ClioClient(options=options) as clio:
        state = run_graph(State(request=request), Runtime(clio, args.rounds))

    print(f"\n== Path taken: {' -> '.join(state.path)}")
    if state.kind == "question":
        print(f"\n{state.answer.strip()}")
    elif state.round:
        outcome = "approved" if state.approved else "not approved"
        print(f"Review: {outcome} after {state.round} round(s)")
    print(f"Cost: ${state.cost_usd:.2f}")
    passed = check(repo, state)
    if not passed:
        print("\nVERDICT: not done")
    elif state.round and not state.approved:
        print(f"\nVERDICT: checks pass, but the reviewers did not approve in {state.round} rounds")
    else:
        print("\nVERDICT: done and checked")
    return 0 if passed and (state.approved or not state.round) else 1


if __name__ == "__main__":
    sys.exit(main())
