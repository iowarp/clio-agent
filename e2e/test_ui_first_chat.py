"""Journey: a person opens CLIO's web interface, asks about a file and reads the answer.

The one browser journey clio-agent keeps (the UI journeys belong to gact-tui): the web
bundle built from the pinned ``external/gact-tui`` is served same-origin by a real server,
Chromium connects, the person types the question, and the page shows the answer that
came from the file, with the tool row above it and the composer ready again
(``scripts/e2e/ui_first_chat.mjs`` holds the browser assertions).

The Linux CI leg builds the bundle and sets ``CLIO_E2E_WEB_DIR``; without it the journey
is skipped elsewhere and fails on that leg.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
from collections.abc import Callable

import pytest
from conftest import REPO, Clio, tool_parts, tool_turn

pytestmark = pytest.mark.e2e


def _web_dir() -> str:
    web = os.environ.get("CLIO_E2E_WEB_DIR", "")
    if web and os.path.isfile(os.path.join(web, "index.html")):
        return web
    if os.environ.get("CI") and sys.platform.startswith("linux"):
        pytest.fail("the Linux CI leg must build the web bundle and set CLIO_E2E_WEB_DIR")
    pytest.skip("needs a built web bundle (CLIO_E2E_WEB_DIR)")


# Boots a real server, then drives Chromium through a full turn.
@pytest.mark.timeout(900)
def test_web_first_chat(own_clio: Callable[..., Clio]) -> None:
    web = _web_dir()
    node = shutil.which("node")
    assert node, "node is not on PATH"
    clio = own_clio("web", extra_env={"CLIO_WEB_DIR": web})
    token = f"plover-{secrets.token_hex(4)}"
    (clio.workspace / "notes.txt").write_text(f"The meeting code is {token}.\n", encoding="utf-8")
    clio.model.play(
        tool_turn(
            "meeting code",
            "read_file",
            {"path": "notes.txt"},
            say="Reading your notes.",
            then="Your notes say: {{tool_result}}",
        )
    )
    clio.start()

    # A person gets in by the link CLIO prints; it works once.
    link = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "clio_agent.ui.cli", "web-link", "--port", str(clio.port)],
        env=clio.env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    ).stdout.strip()
    assert link.startswith(f"{clio.url}/#sign-in="), link
    browser = subprocess.run(  # noqa: S603 - fixed argv
        [
            node,
            "scripts/cloud/ui_check.mjs",
            "--ui",
            link,
            "--agent",
            clio.url,
            "--label",
            "e2e-first-chat",
            "--send",
            "What is the meeting code in notes.txt?",
            "--settle",
            "180000",
            "--steps",
            "scripts/e2e/ui_first_chat.mjs",
        ],
        cwd=REPO,
        env={**os.environ, "E2E_TOKEN": token, "CLAUDE_PROJECT_DIR": str(REPO)},
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    report = browser.stdout[browser.stdout.find("{") :] if "{" in browser.stdout else "{}"
    assert browser.returncode == 0, (
        f"the browser journey failed:\n{browser.stdout[-4000:]}\n{browser.stderr[-2000:]}"
        f"{clio.explain()}"
    )
    errors = json.loads(report).get("consoleErrors", [])
    assert not [error for error in errors if error.startswith("pageerror")], errors

    with clio.client() as client:
        sessions = client.sessions.list(include_all_workspaces=True)
        assert sessions, "the UI's conversation is not on the server"
        reads = [
            part for s in sessions for part in tool_parts(client.messages.list(s.id), "read_file")
        ]
        assert reads, f"the UI's turn made no read_file call{clio.explain()}"
