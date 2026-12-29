"""Give an agent data, and a key for a service, that this machine keeps.

    clio-agent setup outside_world.py        # once: asks for what is missing, and saves it
    python outside_world.py                  # then it runs with nobody there

Any text will do as the registry's key: ``gauge_registry/`` stands for a service that wants
one. The demo's gauges are a folder outside the workspace, attached read only. The script
asks a question that needs both, and checks the answer itself.

    python outside_world.py --house http://homeassistant.local:8123

runs an agent on your own Home Assistant instead, with the token in ``HA_TOKEN``.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from clio import ClaudeCode, McpServer, PluginRoot, Provider, Scratch, Secret, data
from clio.marketplace.default import StandardAgent, home_assistant
from clio.setup_check import SetupRequired
from clio.url import Url

READINGS = {"boise": [2.1, 2.2, 2.4], "payette": [1.8, 2.9, 4.6], "weiser": [3.0, 2.9, 3.1]}
GAUGES = Path(tempfile.gettempdir()) / "clio-demo-gauges"


class Hydrologist(StandardAgent):
    """A hydrologist that reads river gauges and says what they show."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    workspace = Scratch()  # an empty folder, removed when the script ends
    data = [data.folder(GAUGES, label="gauges")]  # read only
    mcp = [
        McpServer.stdio(
            "registry",
            command="uv",
            args=["run", "--script", PluginRoot / "gauge_registry/main.py"],
            files=["gauge_registry/"],
            env={"REGISTRY_KEY": Secret.vault("gauge-registry")},
            start_timeout=300,  # the first start downloads the server's packages
        )
    ]


def ask_the_house(address: str, model: Provider | None) -> int:
    """Run an agent on a Home Assistant, whose address and token are this run's alone."""

    house = home_assistant(url=Url(address), token=Secret.env("HA_TOKEN"))

    class Steward(StandardAgent):
        """A steward that answers questions about a house."""

        model = ClaudeCode("claude-sonnet-5-5")
        plugins = [house]

    result = Steward.run("Which lights are on, and what is the warmest room?", model=model)
    print(result.text or result.error)
    return 0 if result.completed else 1


def demo_gauges() -> None:
    """Write the gauges' readings, one file each."""

    GAUGES.mkdir(exist_ok=True)
    for name, levels in READINGS.items():
        rows = [f"2024-06-0{day},{level}" for day, level in enumerate(levels, start=1)]
        (GAUGES / f"{name}.csv").write_text("\n".join(["date,metres", *rows]) + "\n", "utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    parser.add_argument("--house", metavar="URL")
    args = parser.parse_args()
    if args.house:
        return ask_the_house(args.house, args.model)

    demo_gauges()
    try:
        result = Hydrologist.run(
            "Which gauge rose the most in the readings, and who looks after it?", model=args.model
        )
    except SetupRequired as missing:
        print(missing)
        return 2

    print(f"\n== Agent ({result.status})\n{result.text}")
    if result.error:
        print(f"Error: {result.error.message}")
    right = "payette" in result.text.lower() and "Lindqvist" in result.text
    print(f"\nVERDICT: {'the right gauge and its keeper' if right else 'not verified'}")
    return 0 if right else 1


if __name__ == "__main__":
    sys.exit(main())
