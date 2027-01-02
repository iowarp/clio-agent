"""One task in one arm, K times: python run.py --arm C --task 3 --model claude-sonnet-5-6 [--fake]"""

from __future__ import annotations

import argparse
import sys

from harness import loop
from harness.tasks import TASKS


def maker(model: str, effort: str, fake: bool, wrong: bool):
    """(the model's name in the results, a function that starts a conversation)."""
    if fake:
        from harness.fake import Fake

        return ("fake-wrong" if wrong else "fake"), lambda system, tools, task, arm: Fake(task, arm, wrong)
    from harness.live import Live

    return model, lambda system, tools, task, arm: Live(model, effort, system, tools, arm, task.format)


def once(arm: str, task: int, model: str, repeat: int, effort: str, fake: bool, wrong: bool = False) -> dict:
    name, make = maker(model, effort, fake, wrong)
    result = loop.run(arm, task, name, repeat, make, effort)
    loop.record(result)
    bad = [f"{n}: {seen}" if seen else n for n, ok, seen in result["items"] if not ok]
    print(
        f"{name} {arm} task {task} ({result['kind']}, {result['format']}) #{repeat}: "
        f"{'PASS' if result['passed'] else 'FAIL'} {len(result['items']) - len(bad)}/{len(result['items'])}, "
        f"{result['turns']} turns, {result['tool_calls']} calls ({result['failed_calls']} failed), {result['seconds']} s, {result['ended']}",
        flush=True,
    )
    for line in bad:
        print(f"    - {line[:300]}", flush=True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", required=True, choices="ABC")
    parser.add_argument("--task", required=True, type=int, choices=sorted(TASKS))
    parser.add_argument("--model", default="claude-sonnet-5-6")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    parser.add_argument("--fake", action="store_true", help="a scripted model; no API call, no key")
    parser.add_argument("--wrong", action="store_true", help="with --fake: the scripted model makes a plausible mistake (arm C)")
    options = parser.parse_args()
    results = [once(options.arm, options.task, options.model, k, options.effort, options.fake, options.wrong) for k in range(1, options.repeat + 1)]
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
