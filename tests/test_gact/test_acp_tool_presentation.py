"""Unit tests for backend ACP ToolPresentation and notice projection."""

from __future__ import annotations

import json
from pathlib import Path

from clio_agent.gact.acp.tool_presentation import (
    apply_permission_resolution,
    close_open_tools,
    present_bridge_call,
    project_tool_frame,
    replacement_diff,
    working_folder,
)


def _fold(frames: list[dict], *, session_id: str = "s", worktree: str = "") -> dict[str, dict]:
    states: dict[str, dict] = {}
    out: dict[str, dict] = {}
    for idx, frame in enumerate(frames):
        row = project_tool_frame(
            states, frame, session_id=session_id, worktree=worktree, now=f"t{idx}"
        )
        if not row.get("internal") and "tool" in row:
            out[row["toolCallId"]] = row["tool"]
        elif row.get("internal"):
            out.pop(row["toolCallId"], None)
    return out


def test_shell_tool_streaming_exit_bytes_and_relative_cwd() -> None:
    tools = _fold(
        [
            {
                "toolCallId": "c1",
                "name": "shell",
                "kind": "execute",
                "status": "pending",
                "rawInput": {"action": "run", "command": 'python -c "1/0"'},
            },
            {
                "toolCallId": "c1",
                "content": [{"type": "content", "content": {"type": "text", "text": "line 1\n"}}],
            },
            {
                "toolCallId": "c1",
                "content": [{"type": "content", "content": {"type": "text", "text": "line 2\n"}}],
            },
            {
                "toolCallId": "c1",
                "status": "completed",
                "content": [
                    {"type": "content", "content": {"type": "text", "text": "ZeroDivisionError"}}
                ],
                "command_result": {
                    "command": 'python -c "1/0"',
                    "cwd": "/wt/pkg/src",
                    "exit_code": 1,
                    "stdout_bytes": 900,
                    "stderr_bytes": 0,
                    "duration_ms": 42,
                },
            },
        ],
        worktree="/wt/",
    )
    shell = tools["c1"]
    assert shell["state"] == "succeeded"
    assert shell["input"]["cwd"] == "/wt/pkg/src"
    assert shell["duration_ms"] == 42
    assert shell["presentation"]["action"] == "Run"
    assert shell["presentation"]["subject"] == "command"
    assert shell["presentation"]["status"] == "failed"
    assert shell["presentation"]["summary"] == "17 of 900 bytes shown"
    term = next(b for b in shell["presentation"]["blocks"] if b["type"] == "terminal")
    assert term["path"] == "pkg/src"
    assert term["exit_code"] == 1
    assert term["text"] == "ZeroDivisionError"
    assert working_folder("/wt", "/wt/") == ""
    assert working_folder("/wt-other", "/wt/") == "/wt-other"


def test_edit_numbers_start_line_from_worktree_file(tmp_path: Path) -> None:
    calc = tmp_path / "calc.py"
    calc.write_text(
        "\n".join(
            [
                "def add(a, b):",
                "    return a + b",
                "",
                "def neg(a):",
                "    return -a",
                "",
                "",
                "def mod(a, b):",
                '    """Remainder."""',
                "    return a % b",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    tools = _fold(
        [
            {
                "toolCallId": "e1",
                "name": "edit_file",
                "kind": "edit",
                "status": "completed",
                "rawInput": {
                    "path": "calc.py",
                    "old_string": "def mod(a, b):\n    return a % b",
                    "new_string": 'def mod(a, b):\n    """Remainder."""\n    return a % b',
                },
            }
        ],
        worktree=str(tmp_path),
    )
    diff = next(b for b in tools["e1"]["presentation"]["blocks"] if b["type"] == "diff")
    assert diff["text"] == (
        '@@ -8,2 +8,3 @@\n def mod(a, b):\n+    """Remainder."""\n     return a % b'
    )
    assert replacement_diff("a\nb", "a\nc", 1).startswith("@@ -1,2 +1,2 @@")


def test_read_search_mcp_envelope_and_internal_hiding() -> None:
    envelope = json.dumps(
        {
            "server": "clio-bridge",
            "tool": "mcp_clio-bridge_x",
            "result": {"content": [{"type": "text", "text": "The branch is main."}]},
        }
    )
    clipped = json.dumps(
        {
            "server": "clio-bridge",
            "tool": "mcp_clio-bridge_x",
            "result": {
                "content": [
                    {"type": "text", "text": '{"available":true,"title":"' + "x" * 200 + '"}'}
                ]
            },
        }
    )[:160]
    tools = _fold(
        [
            {
                "toolCallId": "r1",
                "kind": "read",
                "status": "completed",
                "locations": [{"path": "/w/stats.py"}],
                "content": [
                    {
                        "type": "content",
                        "content": {"type": "text", "text": "```\n4\timport math\n5\t\n```"},
                    }
                ],
            },
            {
                "toolCallId": "g1",
                "name": "glob_files",
                "kind": "search",
                "status": "completed",
                "rawInput": {"glob": "*.py"},
                "content": [{"type": "content", "content": {"type": "text", "text": "calc.py"}}],
            },
            {
                "toolCallId": "m1",
                "name": "mcp_clio-bridge_x",
                "title": "Clio X",
                "kind": "other",
                "status": "completed",
                "content": [{"type": "content", "content": {"type": "text", "text": envelope}}],
            },
            {
                "toolCallId": "m2",
                "name": "mcp_clio-bridge_x",
                "title": "Clio Clip",
                "kind": "other",
                "status": "completed",
                "content": [{"type": "content", "content": {"type": "text", "text": clipped}}],
            },
            {
                "toolCallId": "i1",
                "name": "tool_search",
                "kind": "other",
                "status": "completed",
                "_meta": {"fx": {"toolCall": {"internal": True}}},
            },
        ]
    )
    assert "i1" not in tools
    read_block = next(b for b in tools["r1"]["presentation"]["blocks"] if b["id"] == "file")
    assert read_block["start_line"] == 4
    assert read_block["language"] == "python"
    assert read_block["text"] == "import math\n"
    assert tools["g1"]["presentation"]["action"] == "Find files"
    assert tools["m1"]["presentation"]["blocks"] == [
        {"id": "output", "type": "text", "text": "The branch is main."}
    ]
    assert tools["m1"]["output"] == envelope
    assert tools["m2"]["presentation"]["blocks"][0]["type"] == "code"
    assert tools["m2"]["presentation"]["blocks"][0]["text"].startswith('{"available":true')


def test_bridge_calls_permission_decision_and_close_open_tools() -> None:
    questions = [{"question": "Format?", "options": [{"label": "JSON"}, {"label": "CSV"}]}]
    waiting = present_bridge_call(
        "mcp_clio-bridge_ask_user_question", {"questions": questions}, None
    )
    answered = present_bridge_call(
        "mcp_clio-bridge_ask_user_question",
        {"questions": questions},
        {"answers": [{"question": "Format?", "answer": "Parquet"}]},
    )
    assert waiting and waiting["action"] == "Ask a question"
    assert waiting["blocks"][0]["text"] == "JSON\nCSV"
    assert answered and answered["blocks"][0]["text"] == "Parquet"

    ctx = present_bridge_call(
        "mcp_clio-bridge_clio_workspace_context",
        {},
        {"available": True, "repository": {"repo_root": "/r", "branch": "main"}},
    )
    assert ctx and "Repository" in ctx["blocks"][0]["text"]

    states: dict[str, dict] = {}
    project_tool_frame(
        states,
        {
            "toolCallId": "p1",
            "name": "shell",
            "kind": "execute",
            "status": "pending",
            "rawInput": {"command": "pytest"},
        },
        session_id="s",
        now="t0",
    )
    apply_permission_resolution(states, {"tool_call_id": "p1", "action": "allow_session"})
    done = project_tool_frame(
        states,
        {
            "toolCallId": "p1",
            "status": "completed",
            "content": [{"type": "content", "content": {"type": "text", "text": "ok"}}],
        },
        session_id="s",
        now="t1",
    )
    assert any(
        b.get("id") == "permission-decision" and b.get("text") == "Allowed for this thread"
        for b in done["tool"]["presentation"]["blocks"]
    )

    open_states: dict[str, dict] = {}
    project_tool_frame(
        open_states,
        {
            "toolCallId": "o1",
            "name": "shell",
            "kind": "execute",
            "status": "in_progress",
            "rawInput": {"command": "make"},
        },
        session_id="s",
        now="t0",
    )
    project_tool_frame(
        open_states,
        {
            "toolCallId": "u1",
            "kind": "execute",
            "status": "failed",
            "rawInput": {"command": "rm"},
            "_meta": {"claudeCode": {"nonExecutionKind": "user-rejected"}},
            "content": [
                {
                    "type": "content",
                    "content": {"type": "text", "text": "The user does not want to proceed."},
                }
            ],
        },
        session_id="s",
        now="t1",
    )
    closed = {
        f["toolCallId"]: f["tool"]
        for f in close_open_tools(open_states, session_id="s", cancelled=False, now="t2")
    }
    assert closed["o1"]["state"] == "failed"
    assert closed["o1"]["presentation"]["status"] == "interrupted"
    assert closed["u1"]["state"] == "denied"
    assert "proceed" not in json.dumps(closed["u1"])
