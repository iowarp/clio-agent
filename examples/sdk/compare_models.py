"""Ask several models the same question at the same time, and compare them.

    python compare_models.py                                                  # the class's model
    python compare_models.py claude_code/claude-sonnet-5-5 ollama/qwen3 --effort high

Each model answers in a conversation of its own. For each one the script prints the answer,
how long it took and what it used.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from clio import ClaudeCode, Effort, Provider, RunResult
from clio.marketplace.default import Standard


class Reader(Standard):
    """A reader who answers a question in two sentences."""

    model = ClaudeCode("claude-haiku-5-5")  # the Claude Code CLI signed in on this machine
    effort = Effort.low
    max_turns = 10


QUESTION = "Why does a hash table need a good hash function?"


async def ask_all(
    models: list[Provider | None], question: str, effort: str | None
) -> list[RunResult]:
    settings = {"effort": effort} if effort else {}  # else the class's
    return await asyncio.gather(
        *(Reader.arun(question, model=model, **settings) for model in models)
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("models", nargs="*", type=Provider.parse, metavar="PROVIDER/MODEL")
    parser.add_argument("--question", default=QUESTION)
    parser.add_argument("--effort", choices=[str(level) for level in Effort])
    args = parser.parse_args()

    results = asyncio.run(ask_all(args.models or [None], args.question, args.effort))

    for result in results:
        used, cost = result.usage, result.usage.cost_usd
        print(f"\n== {result.settings['model'].value}, effort {result.settings['effort'].value}")
        print(f"{result.duration_s:.1f} s, {used.tokens_output} tokens written", end=", ")
        print("cost not reported" if cost is None else f"${cost:.4f}")
        print(result.text or result.error)
    return 0 if all(result.status == "completed" for result in results) else 1


if __name__ == "__main__":
    sys.exit(main())
