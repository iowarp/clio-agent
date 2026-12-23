"""Run an agent on another machine, over SSH.

CLIO works where the files are. This script reaches a Linux machine with your own ``ssh``
(its ``~/.ssh/config`` entry, keys, agent and jump hosts), connects to the CLIO running
there or installs and starts one, and has an agent report on a folder of that machine.

    python remote_ssh.py polaris /lus/grand/projects/wx/run12
    python remote_ssh.py polaris /lus/grand/projects/wx/run12 --keep

``ssh polaris`` must work without asking anything. The model's key is read here and given
to the CLIO this script starts. Without ``--keep`` that CLIO stops when the script ends;
one that already ran is left alone either way.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from clio import Anthropic, Provider
from clio.deploy import Remote, Ssh
from clio.marketplace.default import Standard


class RunReader(Standard):
    """A reader of simulation runs that says what a run did and whether it finished."""

    model = Anthropic("claude-sonnet-5-5")  # reads ANTHROPIC_API_KEY on this machine
    max_turns = 30


def main(argv: Sequence[str] | None = None) -> int:
    """Run the reader on the folder named on the command line, and print its answer."""

    parser = argparse.ArgumentParser(description="Report on a folder of another machine.")
    parser.add_argument("host", help="a Host of ~/.ssh/config, or a host name")
    parser.add_argument("folder", help="the folder to report on, on that machine")
    parser.add_argument("--port", type=int, default=17800, help="the CLIO port there")
    parser.add_argument("--install-root", default="~/.clio", help="where CLIO lives there")
    parser.add_argument("--keep", action="store_true", help="leave a CLIO started here running")
    parser.add_argument("--model", type=Provider.parse, help="<provider>/<model>")
    args = parser.parse_args(argv)

    machine = Remote(
        Ssh(args.host),
        port=args.port,
        install_root=args.install_root,
        keep=args.keep,
    )
    result = RunReader.run(
        "What did the run in this folder do, and did it finish?",
        on=machine,
        workspace=args.folder,
        model=args.model,
    )
    print(result.text)
    if result.error is not None:  # say why, when the run did not complete
        print(f"{result.status}: {result.error.code}: {result.error.message}", file=sys.stderr)
    return 0 if result.status == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
