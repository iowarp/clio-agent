"""A graph, LangGraph style: write, review, and revise until the reviewer approves.

    python graph.py                  # implement a built-in demo spec
    python graph.py --rounds 5       # allow up to five review rounds

    implement -> review -> approved or out of rounds? -> END
                   ^                  | no
                   +---- revise <-----+

The graph and its state live in this script; each node is a CLIO agent run. The
implementer keeps one conversation across rounds, so a revision sees its earlier work.
The reviewer starts fresh each round, writes its own checks from the spec and returns a
verdict, which the conditional edge reads. Afterward, the script runs acceptance tests
the agents never saw. See README.md beside this file.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from clio import Agent, ClaudeCode, ClioClient, ClioOptions, Provider, RunSession


# The agents behind the nodes, defined here and sent to CLIO when first used.
class Implementer(Agent):
    id = "spec-implementer"
    role = "a Python developer who implements a specification exactly and tests it"
    plugins = Agent.plugins + ["workspace", "shell"]


class Reviewer(Agent):
    id = "spec-reviewer"
    role = "a strict code reviewer who checks an implementation against its specification"
    plugins = Agent.plugins + ["workspace", "shell"]


MODEL = ClaudeCode(model="claude-sonnet-5-5")
END = "END"


# The graph's state: what every node reads and updates.
@dataclass
class State:
    round: int = 0
    approved: bool = False
    issues: list[str] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    cost_usd: float = 0.0


@dataclass
class Runtime:
    """What the nodes call: the client and the implementer's own conversation."""

    clio: ClioClient
    implementer: RunSession
    max_rounds: int


# The nodes.
def implement(state: State, rt: Runtime) -> None:
    result = rt.implementer.run(
        "Implement slugify in slug.py exactly as SPEC.md says. Add tests for every rule "
        "to test_slug.py and run `python -m unittest -v`. Report what you implemented."
    )
    _spent(state, result, "implement")


def review(state: State, rt: Runtime) -> None:
    state.round += 1
    result = rt.clio.run(
        "Review slug.py against SPEC.md. Do not edit slug.py or test_slug.py. Write your "
        "own checks for every rule of the spec, including edge cases the existing tests "
        "miss, in .review/check_slug.py, and run them. End your answer with one line of "
        'JSON: {"approved": true or false, "issues": ["each rule the code breaks, with '
        'the input, the expected and the actual output"]}.',
        agent=Reviewer,
    )
    _spent(state, result, f"review {state.round}")
    state.approved, state.issues = verdict(result.text)
    print(f"  verdict  {'approved' if state.approved else f'{len(state.issues)} issue(s)'}")
    for issue in state.issues:
        print(f"           - {issue}")


def revise(state: State, rt: Runtime) -> None:
    issues = "\n".join(f"- {issue}" for issue in state.issues)
    result = rt.implementer.run(
        "The reviewer found these problems. Fix each in slug.py, add a test for it to "
        f"test_slug.py and run the suite again.\n\n{issues}"
    )
    _spent(state, result, "revise")


# The edges: two fixed, one conditional.
def after_review(state: State, rt: Runtime) -> str:
    if state.approved or state.round >= rt.max_rounds:
        return END
    return "revise"


NODES = {"implement": implement, "review": review, "revise": revise}
EDGES = {"implement": "review", "revise": "review", "review": after_review}


def run_graph(state: State, rt: Runtime, start: str = "implement") -> State:
    node = start
    while node != END:
        print(f"  node     {node}")
        NODES[node](state, rt)
        edge = EDGES[node]
        node = edge(state, rt) if callable(edge) else edge
    return state


def verdict(text: str) -> tuple[bool, list[str]]:
    """The reviewer's closing JSON line; a review without one is not an approval."""

    for match in reversed(re.findall(r"\{[^{}]*\"approved\"[^{}]*\}", text)):
        try:
            data = json.loads(match)
        except json.JSONDecodeError:
            continue
        return data.get("approved") is True, [str(issue) for issue in data.get("issues") or []]
    return False, ["The review ended without a verdict line; review again and end with one."]


def _spent(state: State, result: object, node: str) -> None:
    usage = getattr(result, "usage", None) or {}
    state.cost_usd += float(usage.get("cost_usd") or 0.0)
    state.log.append(f"{node}: {getattr(result, 'status', '?')}")
    if getattr(result, "status", "") != "completed":
        raise RuntimeError(f"{node} did not complete: {getattr(result, 'error', None)}")


SPEC = """\
# slugify(text: str, max_length: int = 40) -> str

1. Lowercase. Accented Latin letters become plain ASCII: é -> e, ü -> u, ñ -> n,
   ß -> ss, æ -> ae, ø -> o.
2. Apostrophes (' and ’) are removed: "don't" -> "dont".
3. Every other run of characters that are not a-z or 0-9 becomes one hyphen. The
   result never starts or ends with a hyphen.
4. Longer than max_length: cut at the last hyphen at or before max_length, so no word
   is split. When the first word alone is longer, cut that word at max_length.
5. An empty result is "n-a".
"""

# Acceptance tests the agents never see: run by this script after the graph ends.
ACCEPTANCE = {
    ("Hello, World!",): "hello-world",
    ("Crème Brûlée",): "creme-brulee",
    ("Straße",): "strasse",
    ("Æsir & Øresund",): "aesir-oresund",
    ("don’t STOP",): "dont-stop",
    ("--  spaced   out  --",): "spaced-out",
    ("the quick brown fox jumps", 15): "the-quick-brown",
    ("supercalifragilistic", 5): "super",
    ("!!!",): "n-a",
}


def demo_repository() -> Path:
    root = Path(tempfile.mkdtemp(prefix="clio-graph-"))
    (root / "SPEC.md").write_text(SPEC, encoding="utf-8")
    stub = '''
        def slugify(text: str, max_length: int = 40) -> str:
            """See SPEC.md."""
            raise NotImplementedError
    '''
    (root / "slug.py").write_text(textwrap.dedent(stub).lstrip(), encoding="utf-8")
    (root / "test_slug.py").write_text("import unittest\n", encoding="utf-8")
    return root


def check(repo: Path) -> bool:
    print("\n== Independent check: acceptance tests the agents never saw")
    passed = True
    for args, expected in ACCEPTANCE.items():
        probe = f"from slug import slugify; print(slugify(*{args!r}))"
        done = subprocess.run(
            [sys.executable, "-c", probe], cwd=repo, capture_output=True, text=True
        )
        actual = done.stdout.strip() or "".join(done.stderr.strip().splitlines()[-1:])
        ok = actual == expected
        passed = passed and ok
        print(f"{'ok  ' if ok else 'FAIL'} slugify{args!r} -> {actual!r} (expected {expected!r})")
    return passed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--rounds", type=int, default=3, help="most review rounds")
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args()
    repo = demo_repository()
    print(f"Repository: {repo}\n")

    options = ClioOptions(workspace=str(repo), provider=args.model or MODEL, max_turns=40)
    with ClioClient(options=options) as clio:
        rt = Runtime(clio, clio.session(agent=Implementer, title="slugify"), args.rounds)
        state = run_graph(State(), rt)

    print(f"\n== Graph ended after {state.round} review round(s): ", end="")
    print("approved" if state.approved else "not approved")
    print("Path: " + " -> ".join(state.log))
    print(f"Cost: ${state.cost_usd:.2f}")
    passed = check(repo)
    print(f"\nVERDICT: {'implemented to spec' if passed else 'not to spec'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
