"""Get an agent's result as a Python object: a bug report's fields, and a list of files.

    python typed_result.py                                          # a built-in demo bug
    python typed_result.py --model anthropic/claude-sonnet-5-5      # on another model

The agent finds the bug and changes nothing. The script reads its findings as typed values
and checks one of them itself. See README.md beside this file for how to install CLIO.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from clio import ClaudeCode, Conversation, Provider
from clio.marketplace.default import Standard


class Report(BaseModel):
    """What was found out about a bug report."""

    reproduced: bool
    root_cause: str
    file: str
    line: int
    severity: Literal["low", "medium", "high"]
    tests_passed: bool = False  # a default makes the field optional


class Triage(Standard):
    """A bug triager that reproduces a report and finds its root cause without fixing it."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    conversation = Conversation.coding
    output_schema = Report  # every run returns a Report
    output_retries = 5  # default 3; 0 fails on the first mismatch


ISSUE = "parse_duration('1h30m') returns 1800 instead of 5400. Single units like '90s' work."
CODE = '''\
"""Parse human durations such as '90s', '15m' or '1h30m' into seconds."""
import re

UNITS = {"h": 3600, "m": 60, "s": 1}


def parse_duration(text: str) -> int:
    total = 0
    for amount, unit in re.findall(r"(\\d+)([hms])", text.strip().lower()):
        total = int(amount) * UNITS[unit]
    return total
'''


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="clio-typed-"))
    (folder / "durations.py").write_text(CODE, encoding="utf-8")

    with Triage(workspace=folder, model=args.model).session() as chat:
        result = chat.run(f"Find the cause of this bug, but do not fix it. {ISSUE}")
        if not result.completed:
            print(f"{result.error.code}: {result.error.message}\n{result.text}")
            return 1
        report = result.output  # a Report
        print(f"{report.file}:{report.line} ({report.severity}) {report.root_cause}")
        print(result.text)  # the answer in prose, unchanged

        names = chat.run("Which functions does that file define?", output_schema=list[str]).output
        print(f"functions: {', '.join(names)}")

    lines = (folder / report.file).read_text(encoding="utf-8").splitlines()
    found = "total =" in lines[report.line - 1]
    print(f"VERDICT: {'the right line' if found else 'another line'}: {lines[report.line - 1]}")
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())
