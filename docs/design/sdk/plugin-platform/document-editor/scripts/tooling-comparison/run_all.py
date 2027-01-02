"""Every arm, task and model, one after the other. Stop it with Ctrl-C or `touch results/STOP`; the
same command goes on where it stopped: a run that is in the results is not done again."""

from __future__ import annotations

import argparse
import json
import sys

from harness import loop
from harness.tasks import TASKS
from run import once


def finished() -> set[tuple]:
    done = set()
    for file in loop.RESULTS.glob("*.jsonl"):
        for line in file.read_text().splitlines():
            r = json.loads(line)
            done.add((r["model"], r["arm"], r["task"], r["repeat"], r["effort"]))
    return done


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", nargs="+", default=["claude-sonnet-5-6", "claude-haiku-5-5"])
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--arms", default="ABC")
    parser.add_argument("--tasks", nargs="+", type=int, default=sorted(TASKS))
    parser.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    parser.add_argument("--fake", action="store_true")
    options = parser.parse_args()
    models = ["fake"] if options.fake else options.models
    stop = loop.RESULTS / "STOP"
    stop.unlink(missing_ok=True)
    done = finished()
    # Arms side by side within a task, so that a stopped pass still compares them.
    plan = [(m, a, t, k, options.effort) for k in range(1, options.repeat + 1) for m in models for t in options.tasks for a in options.arms]
    left = [p for p in plan if p not in done]
    print(f"{len(plan)} runs, {len(plan) - len(left)} done already", flush=True)
    broken = 0
    for model, arm, task, repeat, effort in left:
        if stop.exists():
            print("Stopped by results/STOP. The same command goes on from here.")
            return 0
        try:
            once(arm, task, model, repeat, effort, options.fake)
            broken = 0
        except KeyboardInterrupt:
            print("\nStopped. The unfinished run is not recorded; the same command goes on with it.")
            return 130
        except Exception as error:  # noqa: BLE001 - an API or harness error is no result of the arm
            broken += 1
            print(f"{model} {arm} task {task} #{repeat}: no result, {type(error).__name__}: {str(error)[:300]}", flush=True)
            if broken == 3:
                print("Three in a row without a result; stopping. The same command tries them again.")
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
