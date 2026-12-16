"""Servers still starting are reported to a tool search, and a stale shipped tool list is not used."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from clio_agent.tools import mcp_prepare, mount_starting
from clio_agent.tools.declared_tools import load_known_tools


def _state(rows: dict[str, dict]):
    return lambda server: rows.get(server)


def test_only_servers_being_prepared_are_reported_with_their_phase() -> None:
    rows = {
        "relay": {"state": mcp_prepare.PREPARING, "phase": "provision", "elapsed_s": 41.0},
        "slicer3d": {"state": mcp_prepare.PREPARING, "phase": "connect", "elapsed_s": 3.0},
        "spack": {"state": mcp_prepare.READY, "phase": "connect"},
    }
    found = mount_starting.starting(
        ["spack", "relay", "slicer3d", "never-recorded"],
        lambda server: server == "slicer3d",
        state=_state(rows),
    )
    assert found == [
        {"server": "relay", "phase": "provision", "elapsed_s": 41.0, "tools_searchable": False},
        {"server": "slicer3d", "phase": "connect", "elapsed_s": 3.0, "tools_searchable": True},
    ]
    assert mount_starting.unlisted(found) == ["relay"]


def test_the_note_separates_unsearchable_servers_from_listed_ones() -> None:
    rows = [
        {"server": "relay", "phase": "provision", "elapsed_s": 41.0, "tools_searchable": False},
        {"server": "slicer3d", "phase": "connect", "elapsed_s": 3.0, "tools_searchable": True},
    ]
    text = mount_starting.note(rows)
    assert "relay (provision)" in text
    assert "not searchable yet" in text
    assert "already listed: slicer3d" in text
    assert "waits until the server is up" in text
    assert mount_starting.note([]) == ""


def test_nothing_is_waited_for_when_every_starting_server_is_listed() -> None:
    rows = [{"server": "slicer3d", "phase": "connect", "tools_searchable": True}]
    assert mount_starting.wait_for_unlisted(rows) == {}


def test_the_wait_ends_when_the_server_stops_preparing() -> None:
    mcp_prepare.record("mount-starting-test", mcp_prepare.READY, "connect")
    try:
        rows = [{"server": "mount-starting-test", "phase": "launch", "tools_searchable": False}]
        after = mount_starting.wait_for_unlisted(rows)
        assert after["mount-starting-test"]["state"] == mcp_prepare.READY
    finally:
        mcp_prepare.forget("mount-starting-test")


def _plugin(tmp_path: Path, *, listed_for: str, version: str) -> SimpleNamespace:
    (tmp_path / "plugin.json").write_text(
        json.dumps({"name": "demo", "version": version}), encoding="utf-8"
    )
    tools = [
        {"name": "describe", "description": "Describe a site.", "inputSchema": {"type": "object"}}
    ]
    (tmp_path / "tools.json").write_text(
        json.dumps({"plugin_version": listed_for, "tools": tools}), encoding="utf-8"
    )
    return SimpleNamespace(
        transport="http", command="", connector="", env={"PLUGIN_ROOT": str(tmp_path)}
    )


def test_a_plugins_shipped_tool_list_is_known_before_its_server_starts(tmp_path: Path) -> None:
    tools, source = load_known_tools("demo", _plugin(tmp_path, listed_for="1.2.0", version="1.2.0"))
    assert source == "plugin_declared"
    assert [tool.name for tool in tools] == ["describe"]


def test_a_tool_list_made_for_another_plugin_version_is_not_used(tmp_path: Path) -> None:
    tools, source = load_known_tools("demo", _plugin(tmp_path, listed_for="1.1.0", version="1.2.0"))
    assert (tools, source) == ([], "")


def test_a_spec_with_no_plugin_root_has_no_shipped_list() -> None:
    spec = SimpleNamespace(transport="http", command="", connector="", env={})
    assert load_known_tools("demo", spec) == ([], "")
