"""Ask a model a question with nothing added: no tools, no CLIO instructions.

    python barebone.py                                  # a built-in question
    python barebone.py "Why is the sky blue?" --raw     # and no system message either

``BareboneAgent`` is CLIO's agent without its plugins. It answers like a chat model, in one
model call. See README.md beside this file for how to run the examples.
"""

from __future__ import annotations

import argparse
import sys

from clio import ClaudeCode, Provider
from clio.marketplace.default import BareboneAgent


class Explainer(BareboneAgent):
    """A patient explainer who answers in two sentences."""

    model = ClaudeCode("claude-haiku-5-5")  # the Claude Code CLI signed in on this machine


class Raw(Explainer):
    """For attention attribution: the model sees only the person's text."""

    role = ""  # no system message at all


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("question", nargs="?", default="Explain Landlock.")
    parser.add_argument("--raw", action="store_true", help="send no system message")
    parser.add_argument(
        "--model",
        type=Provider.parse,
        metavar="PROVIDER/MODEL",
        help="instead of the class's, e.g. anthropic/claude-haiku-5-5",
    )
    args = parser.parse_args()
    agent = Raw if args.raw else Explainer

    result = agent.run(args.question, model=args.model)

    print(result.text or result.error)
    return 0 if result.completed else 1


if __name__ == "__main__":
    sys.exit(main())
