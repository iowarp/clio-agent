"""Decide which tools and models a CLIO agent may use.

    python settings.py                 # a reviewer that only reads
    python settings.py --code-mode     # an analyst that works only by writing scripts

Each works on a small demo folder. The script then prints who chose each setting, and
checks for itself that the reviewer changed nothing.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from clio import Agent, ClaudeCode, Effort, Mode, Provider
from clio.marketplace.default import StandardAgent, core, delegation, shell
from clio.policy import All, Main, Sampling, ToolPolicy


class Reviewer(StandardAgent):
    """Reviews code by reading it."""

    model = ClaudeCode("claude-sonnet-5-5")
    fast_model = ClaudeCode("claude-haiku-5-5")  # titles and other helper work
    subagent_models = {delegation.subagents.explore: Main}  # the model above, not the fast one

    tool_policy = ToolPolicy(deny=[shell.tools.shell_bash, core.tools.run_python])  # runs nothing
    mode = Mode.plan  # and changes no file: it reads and proposes
    effort = Effort.high


class Analyst(StandardAgent):
    """Answers questions about data files with scripts, not one call at a time."""

    model = ClaudeCode("claude-sonnet-5-5")
    tool_policy = ToolPolicy(model=None, code=All)
    sampling = Sampling(max_tokens=8000)


DEMO = {
    "mean.py": "def mean(values):\n    return sum(values) / len(values)\n",
    "readings.csv": "site,value\n" + "".join(f"{'abc'[n % 3]},{n * n}\n" for n in range(60)),
}
REVIEW = "Review mean.py: which input makes it fail, and what would you change?"
QUESTION = "In readings.csv, which site has the highest mean value, and what is it?"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--code-mode", action="store_true", help="run the analyst")
    parser.add_argument(
        "--model", type=Provider.parse, metavar="PROVIDER/MODEL", help="for all of the work"
    )
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="clio-settings-"))
    for name, text in DEMO.items():
        (folder / name).write_text(text, encoding="utf-8")

    agent: type[Agent] = Analyst if args.code_mode else Reviewer
    models = {"model": args.model, "fast_model": args.model} if args.model else {}
    result = agent.run(QUESTION if args.code_mode else REVIEW, workspace=folder, **models)

    print(f"\n== {agent.__name__} ({result.status})\n{result.text}\n")
    for name in ("model", "fast_model", "subagent_models", "tool_policy", "sampling"):
        setting = result.settings[name]
        print(f"{name}: {setting.value}  ({setting.source})")

    untouched = (folder / "mean.py").read_text(encoding="utf-8") == DEMO["mean.py"]
    print(f"\nVERDICT: {result.status}, mean.py {'unchanged' if untouched else 'CHANGED'}")
    return 0 if result.completed and untouched else 1


if __name__ == "__main__":
    sys.exit(main())
