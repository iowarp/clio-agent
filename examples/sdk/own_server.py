"""Run an agent on a CLIO server of its own: other settings, and no write fence.

    python own_server.py "Install the project's tools and say what you installed"
    python own_server.py                       # a prompt that shows the server is reused

The script starts a server with its own settings beside the CLIO you may have open, and
leaves it up for a while. Run it again within that time and the start is gone.
"""

from __future__ import annotations

import argparse

from clio import ClaudeCode, Conversation, Provider
from clio.deploy import Local
from clio.marketplace.default import Standard


class Installer(Standard):
    """An installer that sets up a project's tools on this machine."""

    model = ClaudeCode("claude-sonnet-5-5")
    conversation = Conversation.coding
    sandbox = False  # its commands may write anywhere this account can


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("prompt", nargs="?", default="Say which folder you are working in.")
    parser.add_argument("--model", type=Provider.parse, help="another model, as provider/model")
    parser.add_argument("--linger", type=float, default=300, help="seconds the server stays up")
    args = parser.parse_args()

    server = Local(
        settings={"limits.lm_call_s": 3600},  # wait up to an hour for one model answer
        linger=args.linger,  # stay up this long after the script, for the next run
    )
    result = Installer(on=server, model=args.model).run(args.prompt, timeout=900)

    print(result.text)
    print(f"sandbox: {result.settings['sandbox'].value['state']}")
    return 0 if result.completed else 1


if __name__ == "__main__":
    raise SystemExit(main())
