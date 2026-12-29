"""Use an agent that runs somewhere else as a peer, with everything said in this file.

    # In another terminal, an agent to talk to. Any A2A agent will do; this one is CLIO's.
    export TRIAGE_TOKEN=$(openssl rand -hex 32)
    python serve_agent.py --port 9100

    python own_peers.py "parse_duration('90') returns 0. I expected 90."              # ask it
    python own_peers.py "parse_duration('90') returns 0. I expected 90." --delegate   # or let an agent decide

The peer is a class in this script: where its agent card is, the token it wants and the
skills it must offer. No plugin and no configuration file are needed. ``TRIAGE_CARD`` names
another address than http://127.0.0.1:9100.
"""

from __future__ import annotations

import argparse
import os
import sys

from clio import A2aExternalAgent, ClaudeCode, Provider, Secret, Status
from clio.marketplace.default import StandardAgent


class Triager(A2aExternalAgent):
    """Reproduces a bug report and says what is wrong."""

    card = os.environ.get("TRIAGE_CARD", "http://127.0.0.1:9100")
    auth = Secret.env("TRIAGE_TOKEN")  # sent as a bearer token; never stored or logged
    required_skills = ("triage",)


class Desk(StandardAgent):
    """A support desk that hands bug reports to the triager and answers the rest itself."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    peers = [Triager]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report")
    parser.add_argument("--delegate", action="store_true", help="ask the desk, not the peer")
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args(argv)

    if args.delegate:
        result = Desk.run(args.report, model=args.model)
    else:
        result = Triager.run(args.report)

    if result.status in (Status.input_required, Status.auth_required):
        print(f"The peer is waiting ({result.status}): {result.text}", file=sys.stderr)
        return 1
    if not result.completed:
        print(f"{result.status}: {result.error.code}: {result.error.message}", file=sys.stderr)
        return 1
    print(result.text)
    for task in result.tasks:
        print(f"  {task.kind}: {task.label} ({task.status})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
