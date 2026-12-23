# /// script
# requires-python = ">=3.12"
# dependencies = ["fastmcp>=3.2"]
# ///
"""A small MCP server: the correction of each sensor, from the table named in OFFSETS."""

import csv
import os
from pathlib import Path

from fastmcp import FastMCP

server = FastMCP("calibration")


@server.tool(annotations={"readOnlyHint": True})
def offset(sensor: str) -> float:
    """What to add to a reading of ``sensor``, in the reading's own unit."""

    with Path(os.environ["OFFSETS"]).open(encoding="utf-8", newline="") as file:
        table = {row["sensor"]: float(row["offset"]) for row in csv.DictReader(file)}
    if sensor not in table:
        raise ValueError(f"No offset for {sensor!r}. The table has: {', '.join(sorted(table))}.")
    return table[sensor]


if __name__ == "__main__":
    server.run()
