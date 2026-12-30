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

from clio.hooks import On
from clio.hooks.events import PromptExpansionEvent, ToolCallEvent
from clio_agent.hooks._hook import Hook, HookKind, HookRun
from clio_agent.hooks._records import recent_records
from clio_agent.hooks.engine import Dispatcher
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
print(json.dumps({"decision": "deny", "reason": json.dumps(dict(os.environ))}))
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


def _event(workspace: Path) -> ToolCallEvent:
    return ToolCallEvent(cwd=str(workspace), tool_name="shell_bash", tool_input={})


def test_a_command_writes_only_the_workspace_and_sees_no_token(
    workspace: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LAB_TOKEN", SECRET)
    monkeypatch.setenv("LAB_FOLDER", "/data/lab")
    script = write_hook_script(workspace, "reach.py", _REACH)
    row = {"id": "reach", "on": ["PreToolUse"], "run": command_run(script, str(outside))}
    dispatcher = dispatcher_from_rows([{**row, "env": ["LAB_FOLDER"]}])

    outcome = dispatcher.fire(On.tool_call, _event(workspace))

    assert outcome.denied is not None, outcome.records
    reason = outcome.denied.reason
    seen = json.loads(reason)
    assert (workspace / "inside.txt").read_text() == "inside"
    assert not outside.exists()
    assert SECRET not in reason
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

    outcome = dispatcher.fire(On.tool_call, _event(workspace))

    assert outcome.denied is not None
    assert not outside.exists()
    assert [record.failure for record in outcome.records] == [reason]
    record = recent_records()[-1]
    assert says in record["message"]
    assert SECRET not in json.dumps(record)


def test_a_claude_code_plugins_command_still_decides(workspace: Path) -> None:
    (hook,) = load_plugin(FIXTURE, trusted=True).hooks
    run = HookRun(HookKind(hook.dialect), command=hook.command, args=hook.args)
    dispatcher = Dispatcher([Hook(hook.id, frozenset({hook.event}), run, source=str(FIXTURE))])

    def expand(command: str) -> bool:
        event = PromptExpansionEvent(cwd=str(workspace), prompt="Do it", command_name=command)
        return dispatcher.fire(On.prompt_expansion, event).denied is not None

    assert expand("commands-fixture:deny-me")
    assert not expand("commands-fixture:other")
