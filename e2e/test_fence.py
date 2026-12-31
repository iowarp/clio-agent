"""Journeys: what the sandbox lets the agent's commands write, and what it asks to read.

Proves the OS write fence end to end: the server reports an active fence, the model asks
the real shell tool to write one file inside the workspace and one outside it, and the
disk shows the first and not the second. The outside target sits in the user's home, not
in a temporary directory, because the fence grants temporary space to commands.

The agent may read the person's files, but it asks before it reads CLIO's own settings,
conversations and logs: by a file tool before the read, by a command after the sandbox
refused it. A yes is for the conversation or for the workspace; a no reaches the agent with
its reason. A stored sign-in is never offered.

Nothing it runs changes a plugin: the sandbox closes a project's plugin folder inside the
workspace, and a file tool waits for the person's yes to that one write.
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
    # The path is put together while the command runs, so it cannot be asked about before.
    show = (
        f"$d='con'; Get-Content \"{clio.home}\\${{d}}fig\\config.yaml\""
        if os.name == "nt"
        else f'd=con; cat "{clio.home}/${{d}}fig/config.yaml"'
    )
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
                {"command": show},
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

    # A command that builds the path is stopped by the sandbox; the same question follows, and a yes lets the
    # same command through. That yes is for the workspace, so another conversation has it.
    card = _ask(clio, command, "Please print the settings.")
    told = _settled(clio, command)
    assert "marker-in-settings" not in told, told
    assert "do not report it as missing" in told, told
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


# Boots a server of its own, whose plugins the journey tries to change.
@pytest.mark.timeout(600)
def test_nothing_the_agent_runs_changes_a_plugin_without_the_person(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio()
    code = 'from clio import Plugin\n\n\nclass Lab(Plugin):\n    """The lab\'s own."""\n'
    project = clio.workspace / ".clio-agent" / "shared" / "plugins" / "lab.py"
    mine = clio.home / "config" / "my-plugins" / "lab_mine.py"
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
    clio.start()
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


# Boots a server of its own, in a home where CLIO keeps its folders by default.
@pytest.mark.skipif(os.name == "nt", reason="the command line is for a POSIX shell")
@pytest.mark.timeout(600)
def test_a_command_line_that_names_clio_settings_is_asked_about(
    own_clio: Callable[..., Clio], tmp_path: Path
) -> None:
    """The command a live model wrote for "how many lines has CLIO's own config.yaml?".

    It joins several reads, sends its errors to its output and ends with success, and the
    sandbox makes the closed file look missing. The agent once told the person that the
    file does not exist.
    """
    # A folder on the way named as CLIO's own are, as a checkout often is: naming it is not
    # naming CLIO's folder.
    person = tmp_path / "clio-agent" / "person"
    roots = {
        "CONFIG": person / ".config",
        "DATA": person / ".local" / "share",
        "STATE": person / ".local" / "state",
        "CACHE": person / ".cache",
    }
    clio = own_clio(
        extra_env={
            "HOME": str(person),
            "CLIO_AGENT_HOME": "",
            **{f"XDG_{role}_HOME": str(root) for role, root in roots.items()},
        }
    )
    config, state = roots["CONFIG"] / "clio-agent", roots["STATE"] / "clio-agent"
    config.mkdir(parents=True)
    (config / "config.yaml").write_text("runtime:\n  environment: seen\n", encoding="utf-8")
    command = (
        f"wc -l {config}/config.yaml; ls -ld {config} {state} 2>&1; ls {state} 2>&1; echo done"
    )
    search = f"find {person} -name config.yaml 2>&1; echo searched"
    clio.model.play(
        [
            *tool_turn(
                "how many lines",
                "shell_bash",
                {"command": command},
                say="Counting.",
                then="Seen: {{tool_result}}",
            ),
            *tool_turn(
                "search for the settings",
                "shell_bash",
                {"command": search},
                say="Searching.",
                then="Seen: {{tool_result}}",
            ),
        ]
    )
    clio.start()
    lines = f" {config}/config.yaml"
    with clio.client() as client:
        refused = client.sessions.create(title="No", approval_mode="ask").id
        allowed = client.sessions.create(title="Yes", approval_mode="ask").id
        searching = client.sessions.create(title="Search", approval_mode="bypass").id

    # No: nothing ran, and the agent is told the file is there and who said no.
    card = _ask(clio, refused, "Please say how many lines the settings have.")
    assert card["summary"] == "Allow reading config.yaml?", card
    assert card["access"]["folders"] == [str((config / "config.yaml").resolve())]
    clio.post(f"/v1/permissions/{card['id']}", {"action": "deny", "answer": "Leave it."})
    told = _settled(clio, refused)
    assert "declined reading" in told and "Leave it." in told, told
    assert "It exists" in told and "No such file" not in told, told

    # Yes: the command is then approved as any command is, runs, and reads the file. Nothing
    # more is asked about the folders it lists beside it.
    card = _ask(clio, allowed, "Please say how many lines the settings have.")
    clio.post(f"/v1/permissions/{card['id']}", {"action": "allow_session"})
    approval = wait_for(lambda: _pending(clio, allowed), 60, "the command's own approval")[0]
    assert approval["id"] != card["id"] and "access" not in approval, approval
    clio.post(f"/v1/permissions/{approval['id']}", {"action": "allow"})
    told = _settled(clio, allowed)
    assert lines in told and f"{config}/config.yaml: No such file" not in told, told
    assert not _pending(clio, allowed)

    # A search that only comes across CLIO's folder asks nobody, and says what it left out.
    with clio.client() as client:
        client.messages.post(searching, "Please search for the settings.")
    told = _settled(clio, searching)
    assert "The results leave out what is inside" in told, told
    assert not _pending(clio, searching)
