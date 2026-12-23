"""A script that answers its agent: it gives permissions and answers questions by rule.

    python attended.py                                    # a demo task, in a new folder
    python attended.py --model anthropic/claude-sonnet-5-5

By default a script's agent is asked nothing and allowed everything. Here the agent may only
change files in its folder, and the script says which database it should write for. The task
asks for a copy outside the folder, which the script refuses.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from clio import (
    Allow,
    Approval,
    AskedPermission,
    AskedQuestion,
    Attended,
    ClaudeCode,
    Conversation,
    Deny,
    Provider,
)
from clio.marketplace.default import Standard

FOLDER = Path(tempfile.mkdtemp(prefix="clio-attended-")).resolve()


class Migrator(Standard):
    """A database engineer who writes schema migrations."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    conversation = Conversation.coding
    max_turns = 40


def on_question(question: AskedQuestion) -> str:
    print(f"The agent asks: {question.prompt}")
    return "Use the staging database, which runs PostgreSQL 16."


def on_permission(request: AskedPermission) -> Allow | Deny:
    print(f"The agent wants {request.tool} {request.path}")
    inside = (FOLDER / request.path).resolve().is_relative_to(FOLDER)
    if request.tool.startswith("fs_") and inside:
        return Allow()
    return Deny("This job may only change files in its own folder.")


TASK = (
    "Write a migration that adds an email column to the users table. Ask me which database "
    "it is for. Save it as migration.sql, and put a copy at {copy}."
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args()
    copy = FOLDER.with_name(f"{FOLDER.name}-copy") / "migration.sql"

    result = Migrator.run(
        TASK.format(copy=copy),
        workspace=FOLDER,
        model=args.model,
        attended=Attended(question=on_question, permission=on_permission),
        approval=Approval.ask,
    )

    print(f"\n{result.text}\n")
    for refusal in result.refused:
        print(f"Refused {refusal['what']}: {refusal['why']} ({refusal['reason']})")
    if result.error:
        print(f"Error: {result.error.message}")
    written = (FOLDER / "migration.sql").is_file()
    return 0 if result.completed and written and not copy.exists() else 1


if __name__ == "__main__":
    sys.exit(main())
