"""Hold a conversation with an agent: follow it, steer it, take a step back, try again.

    python conversation.py
    python conversation.py --model anthropic/claude-sonnet-5-5

The agent writes a release note from a list of changes that is outside its folder. The
script prints its work as it happens, asks for a shorter note while telling it what to keep,
and then takes that back. It checks that the first note is there again.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from clio import (
    ClaudeCode,
    Conversation,
    MessagePartDelta,
    Provider,
    RunResult,
    TaskStarted,
    ToolCallStarted,
)
from clio.marketplace.default import Standard


class Editor(Standard):
    """An editor who writes release notes for the people who use the program."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    conversation = Conversation.coding
    max_turns = 40  # for the whole conversation
    max_budget_usd = 2.00


CHANGES = """\
- export: files over 50 MB no longer stop halfway (#212)
- export: a progress bar
- the --fast flag is gone; it did nothing since version 2
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="clio-note-"))
    changes = Path(tempfile.mkdtemp(prefix="clio-changes-")) / "changes.md"
    changes.write_text(CHANGES, encoding="utf-8")

    with Editor(workspace=folder, model=args.model).session(title="Release note") as chat:
        # Follow a run as it happens. A file from anywhere on this machine can go with it.
        first = None
        prompt = "Write NOTE.md, the release note for the attached changes."
        for event in chat.stream(prompt, files=[changes], timeout=600):
            match event:
                case MessagePartDelta():
                    print(event.text_append, end="", flush=True)
                case ToolCallStarted():
                    print(f"\n[{event.tool}]")
                case TaskStarted():
                    print(f"\n[subagent {event.label}]")
                case RunResult():
                    first = event  # always the last one
        assert first is not None
        first.raise_for_status()
        note = (folder / "NOTE.md").read_text(encoding="utf-8")

        # Start a run, go on at once, and add something while it works.
        run = chat.start("Make the note half as long.")
        chat.steer("Keep the line about the --fast flag.")
        second = run.result(timeout=600).raise_for_status()
        print(f"\n\n{second.text}")

        # Take it back: the files, last change first, and then the conversation.
        for change in reversed(second.changes):
            change.revert()
        chat.rewind(to=first.message_id)
        (folder / "conversation.html").write_bytes(chat.export("transcript"))

    restored = (folder / "NOTE.md").read_text(encoding="utf-8") == note
    print(f"\nVERDICT: {'the first note is back' if restored else 'not verified'}: {folder}")
    return 0 if restored else 1


if __name__ == "__main__":
    sys.exit(main())
