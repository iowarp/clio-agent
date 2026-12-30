"""A hook's command runs in the sandbox of its conversation, without the server's environment.

Each case starts the real command through the dispatcher, behind the sandbox this machine
resolves, and looks at what the command could reach: the disk, its environment, and what its
record says when it was stopped.
"""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Iterator
from pathlib import Path

import pytest

from clio_agent.gact.hooks import HookDispatcher
from clio_agent.gact.hooks.config import HookEntry, HookMatch, HookRun
from clio_agent.gact.hooks.wire import HookEnvelope
from clio_agent.plugins.loader import load_plugin
from clio_agent.runtime import sandbox
from tests.test_gact._hook_fixtures import command_run, dispatcher_from_rows, write_hook_script

pytestmark = pytest.mark.linux_fence

FIXTURE = (
    Path(__file__).parents[2] / "external/clio-agent-marketplace/testing/plugins/commands-fixture"
)
SECRET = "lab-token-value-5f3a"

_REACH = """
import json, os, sys
event = json.load(sys.stdin)
with open(os.path.join(event["cwd"], "inside.txt"), "w") as file:
    file.write("inside")
try:
    open(sys.argv[1], "w").write("outside")
except OSError as exc:
    print(exc, file=sys.stderr)
print(json.dumps({"decision": "allow", "reason": json.dumps(dict(os.environ))}))
"""


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A workspace, on a machine whose real sandbox works."""

    monkeypatch.setattr(sandbox, "_STATE", None)
    if not sandbox.install_sandbox().active:
        pytest.skip("no working sandbox on this machine")
    folder = tmp_path / "lab"
    folder.mkdir()
    return folder


@pytest.fixture
def outside(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A file this account may write and no conversation may."""

    import pwd

    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", "")
    file = Path(pwd.getpwuid(os.getuid()).pw_dir) / f"clio-hook-{secrets.token_hex(4)}.txt"
    yield file
    file.unlink(missing_ok=True)


def _event(workspace: Path) -> HookEnvelope:
    return HookEnvelope(
        hook_event_name="PreToolUse", cwd=str(workspace), tool_name="shell_bash", tool_input={}
    )


def test_a_command_writes_only_the_workspace_and_sees_no_token(
    workspace: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LAB_TOKEN", SECRET)
    monkeypatch.setenv("LAB_FOLDER", "/data/lab")
    script = write_hook_script(workspace, "reach.py", _REACH)
    row = {"id": "reach", "on": ["PreToolUse"], "run": command_run(script, str(outside))}
    dispatcher = dispatcher_from_rows([{**row, "env": ["LAB_FOLDER"]}])

    outcome = dispatcher.dispatch("PreToolUse", _event(workspace))

    assert outcome.records[0]["status"] == "completed", outcome.records
    seen = json.loads(outcome.reason)
    assert (workspace / "inside.txt").read_text() == "inside"
    assert not outside.exists()
    assert SECRET not in outcome.reason
    assert seen["LAB_FOLDER"] == "/data/lab"
    assert seen["PATH"] and seen["HOME"]


@pytest.mark.parametrize(
    ("body", "reason", "says"),
    [
        (
            "import sys; open(sys.argv[1], 'w')",
            "hook_sandbox_denied",
            "could not write outside the workspace",
        ),
        (
            "import os; os.environ['LAB_TOKEN']",
            "hook_env_withheld",
            "LAB_TOKEN is not passed to hooks: declare it",
        ),
    ],
)
def test_a_stopped_command_says_why(
    workspace: Path,
    outside: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    reason: str,
    says: str,
) -> None:
    monkeypatch.setenv("LAB_TOKEN", SECRET)
    script = write_hook_script(workspace, "guard.py", body)
    dispatcher = dispatcher_from_rows(
        [
            {
                "id": "guard",
                "on": ["PreToolUse"],
                "run": command_run(script, str(outside)),
                "failClosed": True,
            }
        ]
    )

    outcome = dispatcher.dispatch("PreToolUse", _event(workspace))

    assert outcome.denied
    assert not outside.exists()
    (record,) = outcome.records
    assert record["reason"] == reason
    assert says in record["error"]
    assert SECRET not in json.dumps(record)


def test_a_claude_code_plugins_command_still_decides(workspace: Path) -> None:
    (hook,) = load_plugin(FIXTURE, trusted=True).hooks
    entry = HookEntry(
        id=hook.id,
        on=frozenset({hook.event}),
        match=HookMatch(),
        run=HookRun(type=hook.dialect, command=hook.command, args=hook.args),
        source=str(FIXTURE),
    )
    dispatcher = HookDispatcher([entry])

    def expand(command: str) -> bool:
        event = HookEnvelope(
            hook_event_name="UserPromptExpansion",
            cwd=str(workspace),
            prompt="Do it",
            payload={"command_name": command, "command_args": ""},
        )
        return dispatcher.dispatch("UserPromptExpansion", event).denied

    assert expand("commands-fixture:deny-me")
    assert not expand("commands-fixture:other")
