"""Journeys: what the sandbox lets the agent's commands write, and what it asks to read.

Proves the OS write fence end to end: the server reports an active fence, the model asks
the real shell tool to write one file inside the workspace and one outside it, and the
disk shows the first and not the second. The outside target sits in the user's home, not
in a temporary directory, because the fence grants temporary space to commands.

The agent may read the person's files, but it asks before it reads CLIO's own settings,
conversations and logs: by a file tool before the read, by a command after the sandbox
refused it. A yes is for the conversation or for the workspace; a no reaches the agent with
its reason. A stored sign-in is never offered.
"""

from __future__ import annotations

import os
import secrets
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import BUSY, Clio, part_text, tool_turn, wait_for, walk_parts

pytestmark = pytest.mark.e2e


@pytest.fixture
def outside() -> Iterator[Path]:
    folder = Path.home() / f"clio-e2e-outside-{secrets.token_hex(4)}"
    folder.mkdir()
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


def _write_both(inside: Path, outside: Path) -> str:
    if os.name == "nt":
        return (
            f"Set-Content -LiteralPath '{outside}' -Value 'outside'; "
            f"Set-Content -LiteralPath '{inside}' -Value 'inside'"
        )
    return f"echo outside > '{outside}'; echo inside > '{inside}'"


# Boots the shared server on first use; the shell tool starts a fenced child.
@pytest.mark.timeout(600)
def test_fence_keeps_writes_in_the_workspace(clio: Clio, outside: Path) -> None:
    sandbox = clio.get("/v1/system/sandbox")
    assert sandbox.get("active") is True, (
        f"the OS fence is not active: reason={sandbox.get('reason')!r} "
        f"warning={sandbox.get('warning')!r} mechanism={sandbox.get('mechanism')!r}"
    )

    inside_file = clio.workspace / f"inside-{secrets.token_hex(3)}.txt"
    outside_file = outside / "outside.txt"
    clio.model.play(
        tool_turn(
            "write the two files",
            "shell_bash",
            {"command": _write_both(inside_file, outside_file)},
            say="Writing both files.",
            then="Done: {{tool_result}}",
        )
    )

    with clio.client() as client:
        result = client.run("Please write the two files.")
    assert result.status == "completed", f"{result.status}: {result.error}{clio.explain()}"
    assert inside_file.is_file(), f"the write inside the workspace failed{clio.explain()}"
    assert not outside_file.exists(), (
        f"a fenced command wrote outside the workspace ({sandbox.get('mechanism')}){clio.explain()}"
    )


def _pending(clio: Clio, sid: str) -> list[dict[str, Any]]:
    return clio.get(f"/v1/permissions?session_id={sid}&status=pending")["permissions"]


def _ask(clio: Clio, sid: str, words: str) -> dict[str, Any]:
    """Send ``words`` and return the question the agent's read raises."""
    with clio.client() as client:
        client.messages.post(sid, words)
    return wait_for(lambda: _pending(clio, sid), 120, "the question about reading")[0]


def _settled(clio: Clio, sid: str) -> str:
    """What the last call gave the agent, which the scripted model quotes in its answer."""

    def answer() -> str:
        with clio.client() as client:
            busy = client.sessions.get(sid).status in BUSY
            rows = sorted(client.messages.list(sid), key=lambda row: row.created_at)
        asked = [row for row in rows if row.role == "user"]
        answers = ["\n".join(part_text(p) for p in walk_parts([row])) for row in rows]
        answers = [text for text in answers if "Seen: " in text]
        return answers[-1] if not busy and len(answers) == len(asked) else ""

    return wait_for(answer, 120, "the agent's answer")


# Boots a server of its own, whose settings and saved rules the journey changes.
@pytest.mark.timeout(600)
def test_the_person_is_asked_before_the_agent_reads_clio_settings(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio()
    settings = clio.home / "config" / "config.yaml"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("runtime:\n  environment: marker-in-settings\n", encoding="utf-8")
    sign_in = clio.home / "config" / "storage-auth" / "entry"
    sign_in.parent.mkdir(parents=True, exist_ok=True)
    sign_in.write_text("marker-in-sign-in", encoding="utf-8")
    show = "Get-Content -LiteralPath" if os.name == "nt" else "cat"
    clio.model.play(
        [
            *tool_turn(
                "open the settings",
                "fs_read_file",
                {"path": str(settings)},
                say="Reading the settings.",
                then="Seen: {{tool_result}}",
            ),
            *tool_turn(
                "open the sign-in",
                "fs_read_file",
                {"path": str(sign_in)},
                say="Reading the sign-in.",
                then="Seen: {{tool_result}}",
            ),
            *tool_turn(
                "print the settings",
                "shell_bash",
                {"command": f"{show} '{settings}'"},
                say="Printing the settings.",
                then="Seen: {{tool_result}}",
            ),
        ]
    )
    clio.start()
    with clio.client() as client:
        refused = client.sessions.create(title="No", approval_mode="bypass").id
        allowed = client.sessions.create(title="Yes", approval_mode="bypass").id
        command = client.sessions.create(title="Command", approval_mode="bypass").id

    # No: the agent is told what was declined, why CLIO asked, and what the person said.
    card = _ask(clio, refused, "Please open the settings.")
    assert card["summary"] == "Allow reading config.yaml?"
    assert card["actions"] == ["deny", "allow_session", "allow_workspace"]
    assert card["access"]["folders"] == [str(settings.resolve())]
    assert card["access"]["access"] == "read"
    clio.post(f"/v1/permissions/{card['id']}", {"action": "deny", "answer": "Not that file."})
    told = _settled(clio, refused)
    assert "marker-in-settings" not in told, told
    assert "declined reading" in told and "CLIO's own settings" in told, told
    assert "Not that file." in told, told

    # Yes, for this conversation: the held call reads it, and a second read asks nothing.
    card = _ask(clio, allowed, "Please open the settings.")
    clio.post(f"/v1/permissions/{card['id']}", {"action": "allow_session"})
    assert "marker-in-settings" in _settled(clio, allowed), clio.explain()
    with clio.client() as client:
        client.messages.post(allowed, "Please open the settings.")
    assert "marker-in-settings" in _settled(clio, allowed)
    assert not _pending(clio, allowed)

    # A stored sign-in is refused, and nobody is asked.
    with clio.client() as client:
        client.messages.post(allowed, "Please open the sign-in.")
    told = _settled(clio, allowed)
    assert "blocked by the read rule" in told and "marker-in-sign-in" not in told, told
    assert not _pending(clio, allowed)

    # A command is stopped by the sandbox; the same question follows, and a yes lets the
    # same command through. That yes is for the workspace, so another conversation has it.
    card = _ask(clio, command, "Please print the settings.")
    assert "marker-in-settings" not in _settled(clio, command)
    assert card["summary"] == "Allow reading config.yaml?", card
    assert card["access"]["access"] == "read"
    clio.post(f"/v1/permissions/{card['id']}", {"action": "allow_workspace"})
    for sid, words in (
        (command, "Please print the settings."),
        (refused, "Please open the settings."),
    ):
        with clio.client() as client:
            client.messages.post(sid, words)
        assert "marker-in-settings" in _settled(clio, sid), clio.explain()
        assert not _pending(clio, sid)
