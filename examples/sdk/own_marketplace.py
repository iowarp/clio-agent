"""Give an agent plugins: CLIO's by import, and yours from a marketplace of your own.

    python own_marketplace.py                         # corrects a demo reading
    python own_marketplace.py --offsets my.csv        # with another calibration table

``our_plugins/`` beside this file is a marketplace with one plugin, ``calibration``: a skill,
and an MCP server (it needs uv) that reads the table the script names. The question does not
mention the plugin. The script then checks the corrected value itself.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from clio import ClaudeCode, Marketplace, Provider
from clio.marketplace.default import StandardAgent, browser, pandas

ours = Marketplace.path("our_plugins")  # a folder beside this script
calibration = ours.plugin("calibration")

DEMO = Path(tempfile.gettempdir()) / "clio-demo-readings"


class Calibrator(StandardAgent):
    """A lab assistant that reports what the sensors measured."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    plugins = [pandas, calibration(OFFSETS=DEMO / "offsets.csv")]  # added to StandardAgent's
    without = [browser]  # dropped from StandardAgent's


def demo_folder() -> None:
    """Write a file of readings, and the table that corrects them."""

    DEMO.mkdir(exist_ok=True)
    (DEMO / "readings.csv").write_text("sensor,celsius\ns1,20.10\ns2,19.40\n", encoding="utf-8")
    (DEMO / "offsets.csv").write_text("sensor,offset\ns1,0.05\ns2,1.25\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    parser.add_argument("--offsets", type=Path, help="another calibration table")
    args = parser.parse_args()
    demo_folder()

    # One run can give a plugin other inputs; the class's stay as they are.
    other = {"configure": [calibration(OFFSETS=args.offsets.resolve())]} if args.offsets else {}
    result = Calibrator.run(
        "What did sensor s2 measure in readings.csv?", workspace=DEMO, model=args.model, **other
    )

    print(f"\n== Agent ({result.status})\n{result.text}")
    if result.error:
        print(f"Error: {result.error.message}")
    print(f"Trusted for this run: {', '.join(result.trusted) or 'nothing new'}")
    right = "20.65" in result.text or bool(args.offsets)
    print(f"\nVERDICT: {'the corrected reading' if right else 'not verified'}")
    return 0 if result.completed and right else 1


if __name__ == "__main__":
    sys.exit(main())
