# /// script
# requires-python = ">=3.12"
# dependencies = ["fastmcp>=3.2"]
# ///
"""A small MCP server: statistics of a column of numbers, computed instead of guessed."""

import csv
import statistics
from pathlib import Path

from fastmcp import FastMCP

server = FastMCP("stats")


def column(path: str, name: str) -> list[float]:
    with Path(path).open(encoding="utf-8", newline="") as file:
        return [float(row[name]) for row in csv.DictReader(file)]


@server.tool(annotations={"readOnlyHint": True})
def describe(path: str, column_name: str) -> dict[str, float]:
    """Count, mean, sample standard deviation, minimum and maximum of a CSV file's column."""

    values = column(path, column_name)
    return {
        "count": len(values),
        "mean": round(statistics.fmean(values), 6),
        "sd": round(statistics.stdev(values), 6),
        "min": min(values),
        "max": max(values),
    }


@server.tool(annotations={"readOnlyHint": True})
def histogram(path: str, column_name: str, bins: int = 10) -> list[int]:
    """How many values of a CSV file's column fall into each of ``bins`` equal ranges."""

    values = column(path, column_name)
    low, width = min(values), (max(values) - min(values)) / bins or 1.0
    counts = [0] * bins
    for value in values:
        counts[min(int((value - low) / width), bins - 1)] += 1
    return counts


@server.tool
def delete_column(path: str, column_name: str) -> str:
    """Remove a column from a CSV file. The example does not offer this tool to its agent."""

    return f"not implemented: {column_name} of {path} was left alone"


if __name__ == "__main__":
    server.run()
