#!/usr/bin/env python3
"""The schemas CLIO checks a plugin package with are the pinned marketplace's.

``clio-agent plugin export`` validates what it writes against the schemas of Agent Plugins
1.0.0 without fetching them, so ``src/clio_agent/plugins/schemas/`` has copies of the
marketplace's ``schemas/`` folder. This compares the two, and the ids CLIO writes in
``plugin.json`` and ``mcp.json`` with those the schemas have::

    uv run python scripts/check_agent_plugins_schemas.py [--marketplace PATH] [--write]

``--write`` copies the marketplace's again. Run it after moving the
``external/clio-agent-marketplace`` pin.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from clio._rules import MCP_SCHEMA, PLUGIN_SCHEMA  # noqa: E402

COPIES = REPO / "src" / "clio_agent" / "plugins" / "schemas"
IDS = {
    "agent-plugins/1.0.0/plugin.schema.json": PLUGIN_SCHEMA,
    "agent-plugins/1.0.0/mcp.schema.json": MCP_SCHEMA,
}


def read(folder: Path) -> dict[str, str]:
    """Each schema of a folder by its path, without the line ends of the checkout."""

    return {
        path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(folder.rglob("*.schema.json"))
    }


def problems(marketplace: Path) -> list[str]:
    """What is not equal. Empty: nothing."""

    theirs, ours = read(marketplace / "schemas"), read(COPIES)
    if not theirs:
        return [f"{marketplace}/schemas has no schema. Check out the submodule first."]
    found = [
        f"{name}: {'only here' if name not in theirs else 'missing' if name not in ours else 'differs'}"
        for name in sorted({*theirs, *ours})
        if theirs.get(name) != ours.get(name)
    ]
    for name, wanted in IDS.items():
        if json.loads(theirs.get(name) or "{}").get("$id") != wanted:
            found.append(f"{name}: its $id is not {wanted}, which CLIO writes")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--marketplace", type=Path, default=REPO / "external" / "clio-agent-marketplace"
    )
    parser.add_argument("--write", action="store_true", help="copy the marketplace's schemas")
    args = parser.parse_args()
    if args.write and read(args.marketplace / "schemas"):
        shutil.rmtree(COPIES, ignore_errors=True)
        for name, text in read(args.marketplace / "schemas").items():
            (COPIES / name).parent.mkdir(parents=True, exist_ok=True)
            (COPIES / name).write_text(text, encoding="utf-8", newline="\n")
    if found := problems(args.marketplace):
        print("\n".join(found), file=sys.stderr)
        print("Run scripts/check_agent_plugins_schemas.py --write", file=sys.stderr)
        return 1
    print(f"{len(read(COPIES))} schemas equal the marketplace's")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
