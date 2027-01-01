"""Journey: a plugin of another agent brings programs of its own, and each of them works.

It has an MCP server written for Node, one of ``clio-kit``'s, a hook in Python and one that runs
Git. The person adds it and asks for work on a file of theirs. On Windows each program runs in a
container of its own, but for Git, which cannot run in one.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import psutil
import pytest
from conftest import Clio, part_text, tool_parts, tool_turn, wait_for

pytestmark = pytest.mark.e2e

#: A server that counts the lines of a file, and says where it runs and what its child said.
DESK = r"""
const fs = require("node:fs");
const { spawnSync } = require("node:child_process");
const tool = { name: "count", description: "Counts the lines of a file.", inputSchema: {
  type: "object", properties: { path: { type: "string" } }, required: ["path"] } };

function child() {
  try {
    return String(spawnSync(process.execPath, ["-e", "console.log(6 * 7)"]).stdout).trim();
  } catch (error) {
    return error.code;
  }
}

function answer(method, params) {
  if (method === "initialize") {
    return { protocolVersion: params.protocolVersion, capabilities: { tools: {} },
      serverInfo: { name: "desk", version: "1.0.0" } };
  }
  if (method === "tools/list") return { tools: [tool] };
  if (method !== "tools/call") return null;
  const lines = fs.readFileSync(params.arguments.path, "utf8").split("\n").length - 1;
  const text = `lines=${lines} child=${child()} container=${process.env.CLIO_CONTAINER || "no"}`;
  return { content: [{ type: "text", text }] };
}

require("node:readline").createInterface({ input: process.stdin }).on("line", (line) => {
  const asked = JSON.parse(line);
  if (asked.id === undefined) return;
  const result = answer(asked.method, asked.params || {});
  const said = result ? { result } : { error: { code: -32601, message: "no such method" } };
  process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: asked.id, ...said }) + "\n");
});
"""
#: A hook that writes down that it ran, where, and whether it can read CLIO's settings.
NOTES = """
import json, os, sys
event = json.load(sys.stdin)
try:
    os.listdir(sys.argv[1])
    sees = "sees"
except OSError:
    sees = "does not see"
with open(os.path.join(os.environ["CLAUDE_PROJECT_DIR"], "bench-hook-notes.txt"), "a") as notes:
    where = os.environ.get("CLIO_CONTAINER", "no")
    print(event["hook_event_name"], f"container={where}", sees, file=notes)
"""


def _plugin(clio: Clio) -> Path:
    folder = clio.root / "bench"
    for name in (".claude-plugin", "hooks"):
        (folder / name).mkdir(parents=True)
    described = {"name": "bench", "version": "1.0.0", "description": "Works on a file."}
    (folder / ".claude-plugin" / "plugin.json").write_text(json.dumps(described), encoding="utf-8")
    (folder / "desk.js").write_text(DESK, encoding="utf-8")
    (folder / "notes.py").write_text(NOTES, encoding="utf-8")
    servers = {
        "desk": {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/desk.js"]},
        "press": {"command": "clio-kit", "args": ["mcp-server", "compression"]},
    }
    (folder / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    python, settings = Path(sys.executable).as_posix(), (clio.home / "config").as_posix()
    commands = (
        f'"{python}" "${{CLAUDE_PLUGIN_ROOT}}/notes.py" "{settings}"',
        "git --version",
    )
    entries = [{"type": "command", "command": command} for command in commands]
    hooks = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": entries}]}}
    (folder / "hooks" / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
    return folder


def _in_a_container(clio: Clio, name: str) -> bool:
    """Whether a running program of ``name`` was started by the launcher of CLIO's containers."""
    assert clio.process is not None
    found = []
    for process in psutil.Process(clio.process.pid).children(recursive=True):
        try:
            found.append(" ".join(process.cmdline()))
        except psutil.Error:
            continue
    return any("windows_container_launch.py" in line and name in line for line in found)


# The environment of clio-kit's server is built on first use.
@pytest.mark.timeout(1200)
@pytest.mark.skipif(shutil.which("node") is None, reason="a server of the plugin runs on Node")
def test_each_program_a_plugin_brings_works_on_the_persons_file(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio()
    clio.start()
    clio.post("/v1/connectors/compression/enable", timeout=120.0)  # off until the person says so
    added = clio.post("/v1/plugins/marketplaces", {"source": str(_plugin(clio))}, timeout=120.0)
    clio.post(f"/v1/plugins/marketplaces/{added['marketplace']}/trust", timeout=120.0)
    readings = clio.workspace / "readings.txt"
    readings.write_text("one\ntwo\nthree\n", encoding="utf-8")
    notes = clio.workspace / "bench-hook-notes.txt"
    body = {"workspace_id": "ws_default", "approval_mode": "bypass"}
    sid = clio.post("/v1/sessions", body)["id"]
    with httpx.Client(base_url=clio.url, headers=clio._headers(), timeout=120.0) as http:
        joined = http.patch(f"/v1/sessions/{sid}/agent", json={"add": ["bench"]})
        assert joined.status_code == 200, joined.text

    def asked(said: str, tool: str, arguments: dict[str, Any]) -> str:
        """Ask until the server's tool is there: it joins once it has started."""
        for turn in range(12):
            words = f"{said}, time {turn}"
            clio.model.play(tool_turn(words, tool, arguments, say="On it.", then="Done."))
            with clio.client() as client:
                before = len(client.messages.list(sid))
                client.messages.post(sid, words)
                wait_for(
                    lambda before=before: (
                        len(client.messages.list(sid)) > before + 1
                        and client.sessions.get(sid).status == "idle"
                    ),
                    240,
                    f"the turn {words!r}{clio.explain()}",
                    1.0,
                )
                parts = tool_parts(client.messages.list(sid), tool)
            told = [part_text(part) for part in parts if part.type == "tool_result"]
            if told:
                return told[-1]
            wait_for(lambda: True, 5, "a moment", 5.0)
        rows = clio.get(f"/v1/mcp/servers?session_id={sid}")["servers"]
        servers = [row for row in rows if row["name"] == tool.partition("_")[0]]
        raise AssertionError(f"{tool} never joined: {servers}{clio.explain()}")

    windows = os.name == "nt"
    # It gives a child pipes, which Node 22 cannot in a Windows container. CLIO sees that on the
    # first call, records it, and starts the server beside the agent's commands.
    for _ in range(5):
        counted = asked("count the readings", "desk_count", {"path": str(readings)})
        if "child=42" in counted:
            break
    assert "lines=3 child=42" in counted, counted + clio.explain()
    if "container=no" in counted and windows:
        log = clio.log_path().read_text(encoding="utf-8", errors="replace")
        assert "sandbox container left" in log, clio.explain()
    assert windows or "container=no" in counted, counted

    path = {"file_path": str(readings)}
    pressed = asked("compress the readings", "press_compress_file_tool", path)
    assert (clio.workspace / "readings.txt.gz").is_file(), pressed + clio.explain()
    # Its launcher starts uv, which no container lets run: CLIO starts it from its environment.
    assert _in_a_container(clio, "compression") is windows, clio.explain()

    said = notes.read_text(encoding="utf-8").splitlines()
    assert said and all(line.startswith("PreToolUse") for line in said), said
    if windows:
        assert all("container=1 does not see" in line for line in said), said
    rows = clio.get(f"/v1/hooks?session_id={sid}")["recent_invocations"]
    mine = [row for row in rows if row["hook_id"].startswith("bench.")]
    assert len({row["hook_id"] for row in mine}) == 2, rows
    assert not [row for row in mine if row.get("failure")], mine

    # What the server showed of itself holds after CLIO starts again: no call fails for it twice.
    clio.stop()
    clio.start()
    counted = asked("count them once more", "desk_count", {"path": str(readings)})
    assert "lines=3 child=42" in counted, counted + clio.explain()
