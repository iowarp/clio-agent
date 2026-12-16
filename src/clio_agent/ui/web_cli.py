"""``clio-agent web``: open the running CLIO server's Web UI in a browser.

The command asks the server for a short-lived, one-use browser ticket
(:mod:`clio_agent.gact.browser_tickets`) and opens ``/?clio_ticket=...``; the server swaps
the ticket for a sign-in cookie. That admits a browser whose socket the server cannot
attribute to this user, such as a Windows browser reaching CLIO in WSL. On WSL the
Windows browser opens (``wslview``, else ``cmd.exe /c start``); elsewhere the default
browser does. When nothing can open a browser the URL is printed instead.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Sequence
from pathlib import Path

import httpx


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clio-agent web", description="Open the running CLIO server's Web UI."
    )
    parser.add_argument("--url", default="", help="CLIO server (default: the local one)")
    return parser


def _on_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8").lower()
    except OSError:
        return False


def _open(url: str) -> bool:
    """Open ``url`` in the user's browser; whether something took it."""
    if _on_wsl():
        if wslview := shutil.which("wslview"):
            subprocess.Popen([wslview, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        if cmd := shutil.which("cmd.exe"):
            # cmd.exe warns about a UNC working directory, so start it from a Windows drive.
            cwd = "/mnt/c" if Path("/mnt/c").is_dir() else None
            subprocess.Popen(
                [cmd, "/c", "start", "", url],
                cwd=cwd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
    try:
        return webbrowser.open(url)
    except webbrowser.Error:
        return False


def run_web_cli(arguments: Sequence[str]) -> int:
    """Run ``clio-agent web`` and return the process exit code."""
    from clio_agent.client import ClioOptions  # noqa: PLC0415
    from clio_agent.client.options import DEFAULT_REQUEST_TIMEOUT_S  # noqa: PLC0415

    args = _parser().parse_args(list(arguments))
    options = ClioOptions(url=args.url, banner=False) if args.url else ClioOptions(banner=False)
    base = options.base_url
    token = options.resolved_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with httpx.Client(
            base_url=base, headers=headers, timeout=DEFAULT_REQUEST_TIMEOUT_S, trust_env=False
        ) as http:
            minted = http.post("/v1/browser-tickets")
            page = http.get("/")
    except httpx.TransportError as exc:
        print(
            f"No CLIO server answers at {base} ({exc}). Start one with 'clio start' "
            "or 'clio-agent serve'.",
            file=sys.stderr,
        )
        return 2
    if "html" not in page.headers.get("content-type", ""):
        print(
            f"The server at {base} does not serve the Web UI. Run 'clio web', or start "
            "the server with CLIO_WEB_DIR set to a built Web bundle.",
            file=sys.stderr,
        )
        return 2
    if minted.is_success:
        ticket = minted.json()
        url = base + str(ticket["path"])
        deadline = f" within {ticket['expires_in']} seconds"
    else:
        print(
            f"The server gave no browser ticket (HTTP {minted.status_code}); a browser "
            "it cannot attribute to you will be asked for its bearer token.",
            file=sys.stderr,
        )
        url = base + "/"
        deadline = ""
    print(f"CLIO web UI: {base}/")
    if not _open(url):
        print(f"Open this link in your browser{deadline}: {url}")
    return 0
