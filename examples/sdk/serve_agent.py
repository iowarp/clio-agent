"""Offer an agent of yours to programs that are not CLIO.

    export TRIAGE_TOKEN=$(openssl rand -hex 32)
    python serve_agent.py --port 9100       # over A2A: any A2A client, at an address
    python serve_agent.py --acp             # over ACP: an editor starts this command

Over A2A the agent has a card at http://127.0.0.1:9100/.well-known/agent-card.json, and
answers JSON-RPC there::

    curl -s http://127.0.0.1:9100/ \
        -H "Authorization: Bearer $TRIAGE_TOKEN" -H "Content-Type: application/json" \
        -H "A2A-Version: 1.0" \
        -d '{"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": {
             "role": "ROLE_USER", "messageId": "1",
             "parts": [{"text": "parse_duration(\"90\") returns 0"}]}}}'

An agent in another CLIO calls it as a peer: an ``A2aExternalAgent`` with that card and token.

Over ACP the editor names the folder the agent works in, and shows what the agent asks:
permission for each change, and its questions. Editors that speak ACP have a setting for
the command of an agent and its arguments: ``python`` and ``/path/to/serve_agent.py --acp``.

Serving ends with Ctrl-C, or when the editor closes the program.
"""

from __future__ import annotations

import argparse
import sys

from clio import ClaudeCode, Provider, Secret
from clio.marketplace.default import StandardAgent
from clio.serve import A2A, ACP, A2ASkill


class Triage(StandardAgent):
    """A bug triager that reproduces a report and says what is wrong."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    max_turns = 200  # the model steps of one caller's whole conversation


def over_a2a(port: int, model: Provider | None) -> None:
    """Serve at an address, to callers that have the token."""

    Triage.serve(
        A2A(
            port=port,
            token=Secret.env("TRIAGE_TOKEN"),
            skills=[
                A2ASkill(
                    "triage",
                    "Reproduces a bug report and names its root cause.",
                    tags=("bugs", "python"),
                )
            ],
        ),
        model=model,
    )


def over_acp(model: Provider | None) -> None:
    """Serve on this program's stdin and stdout, to the editor that started it."""

    Triage.serve(ACP(), model=model)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--port", type=int, default=9100, help="where to serve over A2A")
    parser.add_argument("--acp", action="store_true", help="serve over ACP instead")
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args()
    if args.acp:
        over_acp(args.model)
    else:
        over_a2a(args.port, args.model)
    return 0


if __name__ == "__main__":
    sys.exit(main())
