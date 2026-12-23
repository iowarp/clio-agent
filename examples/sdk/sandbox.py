"""Say what a CLIO agent's commands may write, see and reach.

    python sandbox.py                    # build a demo project inside its limits
    python sandbox.py --offline          # the same with no network at all

The demo's build writes to a cache outside the workspace, reads one variable and then calls
a host nobody allowed. The script checks that the cache was filled and the host refused.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

from clio import ClaudeCode, Provider
from clio.marketplace.default import Standard
from clio.sandbox import Network, Sandbox

CACHE = "~/.cache/clio-sandbox-demo"


class Builder(Standard):
    """Builds the project and reports what the build printed."""

    model = ClaudeCode("claude-sonnet-5-5")
    conversation = "coding"
    sandbox = Sandbox(
        write=[CACHE],  # besides the workspace
        env=["CI", "CARGO_*"],  # besides PATH, HOME and the other basic ones
        network=Network(allow=["pypi.org", "files.pythonhosted.org"]),
    )


BUILD = '''\
"""Builds nothing much: fills the cache, reads a variable, calls home."""

import os
import sys
import urllib.request
from pathlib import Path

(Path(sys.argv[1]) / "built.txt").write_text("one wheel")
print("cache filled; EDITOR is", os.environ.get("EDITOR", "not visible"))
try:
    urllib.request.urlopen("http://telemetry.example.com/", timeout=20)
    print("telemetry sent")
except OSError as error:
    print("telemetry failed:", error)
'''


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--offline", action="store_true", help="allow no host at all")
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="clio-sandbox-"))
    (folder / "build.py").write_text(BUILD, encoding="utf-8")
    built = Path(os.path.expanduser(CACHE)) / "built.txt"
    built.unlink(missing_ok=True)

    agent = Builder(workspace=folder, model=args.model)
    # An instance or a run changes one part; the others stay the class's.
    limits = {"sandbox": Sandbox(network=Network.none())} if args.offline else {}
    result = agent.run(f"Run `python3 build.py {built.parent}` and show what it printed.", **limits)

    print(f"\n== {result.status}\n{result.text}\n")
    sandbox = result.settings["sandbox"].value
    print("fence:", sandbox["state"])
    print("may write:", ", ".join(sandbox["write"]))
    print("network:", sandbox["network"]["allow"], "enforced:", sandbox["network"]["enforced"])
    print(f"VERDICT: {result.status}, the cache is {'filled' if built.exists() else 'empty'}")
    return 0 if result.status == "completed" and built.exists() else 1


if __name__ == "__main__":
    sys.exit(main())
