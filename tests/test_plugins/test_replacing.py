"""A plugin's tool in the place of another plugin's, as the agent's resolution has it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from clio import Agent
from clio_agent.plugins.loader import load_plugin
from clio_agent.plugins.resolve import Catalog, Resolution, ResolutionError, resolve_agent

from .helpers import NATIVE, plugin, tools_module

READER = """\
from clio import tool
from clio.host import PluginHost

@tool(replaces="{of}"{said})
async def {name}(path: str, host: PluginHost):
    "Reads a file, except a protected one."
    return await host.tools.original({{"path": path}})
"""
OWN = """\
from clio import tool

@tool(read_only=True, permission="ask")
def lab_reading(run: str) -> str:
    "One reading."
    return run
"""


def _reader(root: Path, name: str, of: str, tool: str = "read", **said: Any) -> Path:
    text = READER.format(of=of, name=tool, said="".join(f", {k}={v!r}" for k, v in said.items()))
    return plugin(root, name, ext={}, files={"ai.iowarp.clio/tools/read.py": text})


def _resolve(*folders: Path) -> Resolution:
    records = [load_plugin(folder, marketplace="lab", trusted=True) for folder in folders]
    assert not [row for record in records for row in record.diagnostics], records

    class Bench(Agent):
        """Reads."""

        id = "bench"
        without = ["core", "memory", "guide", "builder"]
        plugins = [f"lab/{record.id}" for record in records]

    catalog = Catalog(records, trusted=lambda _record: True, native_tools=NATIVE)
    return resolve_agent(catalog, Bench.spec(), marketplace="lab")


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    servers = {"lab": {"type": "stdio", "command": "lab"}}
    ext = {"servers": {"lab": {"tools": {"write": {"permission": "deny"}}}}}
    return plugin(
        tmp_path,
        "workspace",
        ext=ext,
        servers=servers,
        files={
            "ai.iowarp.clio/tools/builtin.py": tools_module("fs_read_file", "shell_bash"),
            "ai.iowarp.clio/tools/own.py": OWN,
        },
    )


def _errors(*folders: Path) -> list[tuple[str, str]]:
    with pytest.raises(ResolutionError) as raised:
        _resolve(*folders)
    return [(row.code, row.message) for row in raised.value.diagnostics if row.severity == "error"]


def test_the_agent_has_one_tool_by_the_originals_name(tmp_path: Path, workspace: Path) -> None:
    before = [tool["name"] for tool in _resolve(workspace).tools]
    lab = _reader(tmp_path, "lab-reader", "workspace.fs_read_file", read_only=True)
    resolved = _resolve(workspace, lab)
    assert [tool["name"] for tool in resolved.tools] == before
    (row,) = [tool for tool in resolved.tools if tool["name"] == "fs_read_file"]
    assert (row["plugin"], row["own_name"], row["read_only"]) == ("lab-reader", "read", True)
    assert (row["original"]["plugin"], row["original"]["kind"]) == ("workspace", "native")

    # The stricter of the two default permissions holds, for a server's tool as well.
    asks = _reader(tmp_path, "asks", "workspace.lab_reading", tool="lab_reading")
    denied = _reader(tmp_path, "denied", "workspace.lab_write", permission="ask")
    rows = {tool["name"]: tool for tool in _resolve(workspace, asks, denied).tools}
    assert rows["lab_reading"]["permission"] == "ask"
    assert (rows["lab_write"]["permission"], rows["lab_write"]["original"]["kind"]) == (
        "deny",
        "mcp",
    )  # noqa: E501


def test_what_cannot_be_replaced_is_a_typed_error(tmp_path: Path, workspace: Path) -> None:
    one = _reader(tmp_path, "one", "workspace.fs_read_file")
    two = _reader(tmp_path, "two", "workspace.fs_read_file")
    ((code, message),) = _errors(workspace, one, two)
    assert code == "tool_replaced_twice" and "one and two both replace" in message

    for of, said, wanted in (
        ("workspace.fs_reed_file", {}, "replaced_tool_missing"),
        ("notes.fs_read_file", {}, "replaced_tool_missing"),
        ("core.ask_user", {}, "tool_not_replaceable"),
        ("workspace.shell_bash", {"read_only": True}, "replacement_less_strict"),
        ("workspace.shell_bash", {"permission": "allow"}, "replacement_less_strict"),
        ("workspace.lab_reading", {"permission": "allow"}, None),
    ):
        folder = _reader(tmp_path / of / str(said), "lab-reader", of, **said)
        if wanted is None:  # the original only reads, and still asks
            (row,) = [t for t in _resolve(workspace, folder).tools if t["name"] == "lab_reading"]
            assert row["permission"] == "ask"
            continue
        ((code, _),) = _errors(workspace, folder)
        assert code == wanted, of
