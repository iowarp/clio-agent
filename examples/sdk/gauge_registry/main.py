# /// script
# requires-python = ">=3.12"
# dependencies = ["fastmcp>=3.2"]
# ///
"""A small MCP server that stands for a service with a key: who looks after which gauge."""

import os

from fastmcp import FastMCP

KEEPERS = {"boise": "Ana Ruiz", "payette": "Tom Lindqvist", "weiser": "Mei Tanaka"}

server = FastMCP("registry")


@server.tool(annotations={"readOnlyHint": True})
def keeper(gauge: str) -> str:
    """Who looks after a river gauge."""

    if not os.environ.get("REGISTRY_KEY"):
        raise ValueError("The registry needs a key.")
    return KEEPERS.get(gauge.lower(), "nobody")


if __name__ == "__main__":
    server.run()
