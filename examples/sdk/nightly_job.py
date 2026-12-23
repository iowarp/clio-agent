"""Run an agent from a scheduler, and say clearly what went wrong when something does.

    python nightly_job.py ~/src/app
    python nightly_job.py ~/src/app --budget 0.10

The exit code says who has to act: 0 the work is done, 1 the agent did not finish it, 2 this
machine is not set up, 3 CLIO could not run it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from clio import (
    ClaudeCode,
    ClioAPIError,
    ClioConnectionError,
    Provider,
    ServerSetupError,
    SetupRequired,
)
from clio.marketplace.default import Standard


class Nightly(Standard):
    """A maintainer who reports what changed in a repository and what looks risky."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    conversation = "coding"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    parser.add_argument("--turns", type=int, default=30, help="the most steps it may take")
    parser.add_argument("--budget", type=float, default=1.00, help="the most it may spend, in USD")
    args = parser.parse_args()

    try:
        result = Nightly.run(
            "Report on the last day's commits.",
            workspace=args.folder,
            model=args.model,
            max_turns=args.turns,
            max_budget_usd=args.budget,
            timeout=1800,
        )
    except SetupRequired as missing:  # a key, a sign-in or an input is not there
        print(missing, file=sys.stderr)
        return 2
    except ServerSetupError as error:  # nothing ran, and nothing was spent
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 3
    except (ClioAPIError, ClioConnectionError) as error:  # CLIO refused, or went away
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 3

    if result.error is not None:
        print(f"{result.status} ({result.error.code}): {result.error.message}", file=sys.stderr)
    for refusal in result.refused:
        print(f"refused {refusal['what']}: {refusal['why']}", file=sys.stderr)
    print(result.text)
    return 0 if result.status == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
