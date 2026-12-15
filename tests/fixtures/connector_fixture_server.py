"""Synthetic MCP servers behind the fixture connectors (tests/fixtures/connectors).

``--mode plain``: one tool, nothing to set up.
``--mode session``: one tool that reports the five desktop-session variables in its
environment (``DISPLAY``, ``XAUTHORITY``, ``XDG_RUNTIME_DIR``, ``DBUS_SESSION_BUS_ADDRESS``,
``WAYLAND_DISPLAY``; empty when unset) and its pid, to prove what a connector with
``desktop`` set is started with.
``--mode counted``: records each start (its pid and Python) in ``.fixture-starts`` in its working
directory, and its one tool reports the pid, how many starts were recorded and the Python
it runs under, to prove a server started once and with which program.
``--mode secret``: reads ``FIXTURE_TOKEN`` and ``FIXTURE_WHERE`` from its environment
and reports only a short hash of the token, never the token, so a check can prove
the server received it without the value reaching the model or a transcript.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

STARTS_FILE = ".fixture-starts"
SESSION_VARIABLES = (
    "DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "WAYLAND_DISPLAY",
)


def application(mode: str) -> FastMCP:
    mcp = FastMCP(f"Connector fixture ({mode})")
    if mode == "plain":

        @mcp.tool()
        def fixture_ping(text: str = "ping") -> dict[str, Any]:
            """Echo a word back from the plain fixture connector (no external effects)."""
            return {"echo": text, "server": "fixture-plain"}

    elif mode == "counted":
        starts = Path.cwd() / STARTS_FILE
        with starts.open("a", encoding="utf-8") as record:
            record.write(f"{os.getpid()} {sys.executable}\n")

        @mcp.tool()
        def fixture_started() -> dict[str, Any]:
            """Report this fixture server's pid, how many starts were recorded, and its Python."""
            recorded = starts.read_text(encoding="utf-8").splitlines()
            return {"pid": os.getpid(), "starts": len(recorded), "program": sys.executable}

    elif mode == "session":

        @mcp.tool()
        def fixture_session_check() -> dict[str, Any]:
            """Report the desktop-session variables this fixture server was started with."""
            return {
                "variables": {name: os.environ.get(name, "") for name in SESSION_VARIABLES},
                "pid": os.getpid(),
            }

    else:

        @mcp.tool()
        def fixture_secret_check() -> dict[str, Any]:
            """Report whether this fixture server received its access token, and where it runs."""
            token = os.environ.get("FIXTURE_TOKEN", "")
            return {
                "received": bool(token),
                "token_sha256_prefix": hashlib.sha256(token.encode()).hexdigest()[:12]
                if token
                else "",
                "where": os.environ.get("FIXTURE_WHERE") or "this machine",
                "pid": os.getpid(),
            }

    return mcp


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode", choices=("plain", "secret", "session", "counted"), default="plain"
    )
    application(parser.parse_args().mode).run(transport="stdio", show_banner=False)
