"""Give an agent tools and hooks that are functions of this script.

    python own_tools.py                                        # answers a demo complaint
    python own_tools.py --model anthropic/claude-sonnet-5-5    # on another model

The functions run in this process, so they use its objects: the customer list and the notes
below stand for your database connection. One hook refuses a command, another sends the
agent back to work when it stops too early. The script then checks the note itself.
"""

from __future__ import annotations

import argparse
import sys

from clio import ClaudeCode, HookEvent, On, Provider, hook, tool
from clio.marketplace.default import StandardAgent, shell

CUSTOMERS = {
    "Ada Park": {"id": "c-17", "plan": "team", "export_limit_mb": 50},
    "Bo Lind": {"id": "c-23", "plan": "free", "export_limit_mb": 5},
}
NOTES: dict[str, str] = {}


@tool(read_only=True, title="Find customer", timeout=15)
def find_customer(name: str) -> dict:
    """Find a customer by full name in the support database."""
    if name not in CUSTOMERS:
        raise LookupError(f"no customer is named {name!r}; try one of {sorted(CUSTOMERS)}")
    return CUSTOMERS[name]


@tool(title="Add note")
def add_note(customer_id: str, note: str) -> str:
    """Write a note on a customer's record, for the support team."""
    NOTES[customer_id] = note
    return f"The note is on {customer_id}."


@hook(On.tool_call, tools=shell.tools, fail_closed=True)  # refuses when this script is gone
def no_force_push(call: HookEvent) -> dict | None:
    if "push --force" in call.args.get("command", ""):
        return hook.deny("Force pushes are not allowed in this job.")
    return None


@hook(On.stop)
def a_note_is_written(_event: HookEvent) -> dict | None:
    return None if NOTES else hook.deny("There is no note yet. Write it before you finish.")


class Support(StandardAgent):
    """A support engineer who answers customers from their record."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    tools = [find_customer, add_note]
    hooks = [no_force_push, a_note_is_written]


COMPLAINT = """\
Ada Park writes that her 80 MB export stops halfway. Find out why from her record, and leave
a note there that says what is wrong and what she can do.
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args()

    result = Support.run(COMPLAINT, model=args.model)

    print(f"\n== Agent ({result.status})\n{result.text}")
    if result.error:
        print(f"Error: {result.error.message}")
    note = NOTES.get("c-17", "")
    print(f"\n== Note on c-17\n{note or '(none)'}")
    done = result.completed and "50" in note
    print(f"\nVERDICT: {'the note names the 50 MB limit' if done else 'not verified'}")
    return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main())
