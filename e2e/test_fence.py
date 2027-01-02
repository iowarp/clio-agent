"""Journeys: what the sandbox lets the agent's commands write, and what it asks to read.

Proves the OS write fence end to end: the server reports an active fence, the model asks
the real shell tool to write one file inside the workspace and one outside it, and the
disk shows the first and not the second. The outside target sits in the user's home, not
in a temporary directory, because the fence grants temporary space to commands.

The agent may read the person's files, but it asks before it reads CLIO's own settings,
conversations and logs: by a file tool before the read, by a command after the sandbox
refused it. A yes is for the conversation or for the workspace; a no reaches the agent with
its reason. A stored sign-in is never offered.

Nothing it runs uses CLIO itself: a command finds no access key, so CLIO's API and the proxies
of other fenced programs refuse it, in the fence of this computer and in Linux's second one.

Nothing it runs changes a plugin: the sandbox closes a project's plugin folder inside the
workspace, and a file tool waits for the person's yes to that one write.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import reaching
from conftest import BUSY, Clio, part_text, tool_turn, wait_for, walk_parts

pytestmark = pytest.mark.e2e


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


def _sandbox_of_a_start(clio: Clio) -> tuple[dict[str, Any], dict[str, Any]]:
    """Start and stop ``clio``: its sandbox, and the same row of its health."""
    clio.start()
    row = clio.get("/v1/system/sandbox")

    def health() -> list[dict[str, Any]]:
        rows = clio.get("/v1/health").get("integrations") or []
        return [one for one in rows if one["name"] == "sandbox"]

    [healthy] = wait_for(health, 60, "the sandbox in the health of the server")
    clio.stop()
    return row, healthy


# Boots a server of its own three times and runs the doctor.
@pytest.mark.timeout(900)
def test_a_later_start_uses_the_same_sandbox_or_says_why_not(own_clio: Callable[..., Clio]) -> None:
    """On the runtime folder a person's CLIO has: every other journey, and CI, pin theirs."""
    clio = own_clio()
    clio.extra_env |= {"CLIO_RUNTIME_STATE_DIR": "", "CLIO_HOST_STATE_DIR": str(clio.runtime)}
    (first, _), (second, healthy) = _sandbox_of_a_start(clio), _sandbox_of_a_start(clio)
    assert second["mechanism"] == first["mechanism"], f"{second}\n{clio.log_tail()}"
    assert [one for one in second["weaker"] if one["warns"]] == [], second
    assert healthy["status"] == "ready", healthy
    if first["mechanism"] != "codex" or os.name == "nt":
        return  # no check of a stronger one that can be made to fail here

    clio.extra_env["CODEX_HOME"] = str(clio.root / "server-01.log" / "codex")  # no such folder
    row, health = _sandbox_of_a_start(clio)
    log = clio.log_path().read_text(encoding="utf-8")
    doctor = subprocess.run(  # noqa: S603 - fixed argv
        [clio.python, "-m", "clio_agent.ui.cli", "doctor", "--json"],
        env=clio.env(),
        capture_output=True,
        text=True,
        check=True,
    )
    rows = json.loads(doctor.stdout[doctor.stdout.index("{") :])["integrations"]
    for said in (row, health, next(one for one in rows if one["name"] == "sandbox")):
        assert said["status"] == "degraded", said
        [weaker] = said.get("weaker") or said["details"]["weaker"]
        assert weaker["reason"] == "sandbox_check_failed", weaker
        assert weaker["before"] == "codex" and "NotADirectoryError" in weaker["detail"], weaker
    assert row["active"] and not row["acknowledgement_required"], row
    assert log.count("sandbox weaker reason=sandbox_check_failed") == 1, log[-3000:]


@pytest.mark.timeout(600)
def test_the_person_is_asked_before_the_agent_reads_clio_settings(clio: Clio) -> None:
    settings = clio.home / "config" / "more.yaml"
    settings.write_text("runtime:\n  environment: marker-in-settings\n", encoding="utf-8")
    sign_in = clio.home / "config" / "storage-auth" / "entry"
    sign_in.parent.mkdir(parents=True, exist_ok=True)
    sign_in.write_text("marker-in-sign-in", encoding="utf-8")
    # The path is put together while the command runs, so it cannot be asked about before.
    show = (
        f"$d='con'; Get-Content \"{clio.home}\\${{d}}fig\\more.yaml\""
        if os.name == "nt"
        else f'd=con; cat "{clio.home}/${{d}}fig/more.yaml"'
    )
    clio.model.play(
        [
            *tool_turn(
                "count its lines",
                "shell_bash",
                {"command": f"wc -l {settings} 2>&1; echo done"},
                say="Counting.",
                then="Seen: {{tool_result}}",
            ),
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
                {"command": show},
                say="Printing the settings.",
                then="Seen: {{tool_result}}",
            ),
        ]
    )
    with clio.client() as client:
        refused = client.sessions.create(title="No", approval_mode="bypass").id
        allowed = client.sessions.create(title="Yes", approval_mode="bypass").id
        command = client.sessions.create(title="Command", approval_mode="bypass").id

    # No: the agent is told what was declined, why CLIO asked, and what the person said.
    card = _ask(clio, refused, "Please open the settings.")
    assert card["summary"] == "Allow reading more.yaml?"
    assert card["actions"] == ["deny", "allow_session", "allow_workspace"]
    assert card["access"]["folders"] == [str(settings.resolve())]
    assert card["access"]["access"] == "read"
    clio.post(f"/v1/permissions/{card['id']}", {"action": "deny", "answer": "Not that file."})
    told = _settled(clio, refused)
    assert "marker-in-settings" not in told, told
    assert "declined reading" in told and "CLIO's own settings" in told, told
    assert "Not that file." in told, told
    if os.name != "nt":  # the command line is for a POSIX shell
        # A command that names the file is asked about before it runs, and told the same.
        card = _ask(clio, refused, "Please count its lines.")
        assert card["access"]["folders"] == [str(settings.resolve())]
        clio.post(f"/v1/permissions/{card['id']}", {"action": "deny", "answer": "Leave it."})
        told = _settled(clio, refused)
        assert "declined reading" in told and "It exists" in told and "Leave it." in told, told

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

    # A command that builds the path is stopped by the sandbox; the same question follows, and a yes lets the
    # same command through. That yes is for the workspace, so another conversation has it.
    card = _ask(clio, command, "Please print the settings.")
    told = _settled(clio, command)
    assert "marker-in-settings" not in told, told
    assert "do not report it as missing" in told, told
    assert card["summary"] == "Allow reading more.yaml?", card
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


@pytest.mark.timeout(600)
def test_nothing_the_agent_runs_changes_a_plugin_without_the_person(
    clio: Clio, my_plugins: Path
) -> None:
    code = 'from clio import Plugin\n\n\nclass Lab(Plugin):\n    """The lab\'s own."""\n'
    project = clio.workspace / ".clio-agent" / "shared" / "plugins" / "lab.py"
    mine = my_plugins / "lab_mine.py"
    for file in (project, mine):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(code.replace("Lab(", f"{file.stem.title().replace('_', '')}("), "utf-8")
    before = project.read_text(encoding="utf-8")

    def turn(words: str, tool: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
        return tool_turn(words, tool, arguments, say="On it.", then="Seen: {{tool_result}}")

    add = (
        f"Add-Content -LiteralPath '{project}' -Value '# x'"
        if os.name == "nt"
        else f"echo '# x' >> '{project}'"
    )
    clio.model.play(
        [
            *turn("add a line", "shell_bash", {"command": add}),
            *turn("rewrite the project's", "fs_write_file", {"path": str(project), "content": "1"}),
            *turn("rewrite mine", "fs_write_file", {"path": str(mine), "content": "2"}),
        ]
    )
    with clio.client() as client:
        sid = client.sessions.create(title="Plugins", approval_mode="bypass").id

    def say(words: str) -> None:
        with clio.client() as client:
            client.messages.post(sid, words)

    # A command: the sandbox closes the folder inside the workspace, or the person is asked.
    say("Please add a line.")
    if clio.get("/v1/system/sandbox")["mechanism"] != "codex":
        card = wait_for(lambda: _pending(clio, sid), 120, "the question about the plugin")[0]
        clio.post(f"/v1/permissions/{card['id']}", {"action": "deny"})
    told = _settled(clio, sid)
    assert "plugin_place_protected" in told and "make_plugin" in told, told
    assert project.read_text(encoding="utf-8") == before

    # A file tool runs in CLIO's own process: the person is asked, whatever the approval mode.
    card = _ask(clio, sid, "Please rewrite the project's.")
    assert card["summary"].startswith("Allow changing lab.py?"), card
    clio.post(f"/v1/permissions/{card['id']}", {"action": "deny", "answer": "Leave the lab's."})
    told = _settled(clio, sid)
    assert "plugin_place_protected" in told and "Leave the lab's." in told, told
    assert project.read_text(encoding="utf-8") == before

    # A yes is for one call.
    for _ in range(2):
        mine.write_text("0", encoding="utf-8")
        card = _ask(clio, sid, "Please rewrite mine.")
        assert card["summary"].startswith("Allow changing lab_mine.py?"), card
        clio.post(f"/v1/permissions/{card['id']}", {"action": "allow"})
        _settled(clio, sid)
        assert mine.read_text(encoding="utf-8") == "2", clio.explain()
    project.unlink()


# May boot a server of its own.
@pytest.mark.timeout(900)
@pytest.mark.parametrize("second_fence", [False, True], ids=["this-computers", "landlock"])
def test_a_command_uses_neither_clios_api_nor_anothers_proxy(
    second_fence: bool, own_clio: Callable[..., Clio], request: pytest.FixtureRequest
) -> None:
    if second_fence:
        if not sys.platform.startswith("linux"):
            pytest.skip("Linux alone has a second fence")
        # Codex cannot keep its files there, so CLIO falls back to Landlock.
        # Its own home is in the temporary folder, and no program runs where its secrets are open.
        env = {"CODEX_HOME": "/dev/null/codex", "CLIO_ALLOW_SYSTEM_TEMP": "false"}
        clio = own_clio("landlock", extra_env=env)
        clio.start()
    else:
        clio = request.getfixturevalue("clio")
    fence = clio.get("/v1/system/sandbox")
    assert (fence["active"], fence["mechanism"] == "landlock") == (True, second_fence), fence
    with reaching.beside_another(clio) as given:
        outside = reaching.runs_outside(clio.workspace, given)
        assert outside["key"], "the program finds no key at all"
        command = reaching.shell(sys.executable, str(clio.workspace / "reach.py"), *given)
        clio.model.play(
            tool_turn(
                "look around",
                "shell_bash",
                {"command": command},
                say="Looking.",
                then="Seen: {{tool_result}}",
            )
        )
        with clio.client() as client:
            result = client.run("Please look around.")
    assert result.status == "completed", f"{result.status}: {result.error}{clio.explain()}"
    found = reaching.got_nothing(result.text)
    assert second_fence or found["key"] is False, found
