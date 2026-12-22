"""A server whose command names no program says so, in typed words (DC5).

The command carries its own typed code, the path, and the entry's ``requires`` words, on
the connector row's error and on the conversation's mount failure.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from clio_agent.connectors.entries import Catalog, load_folder
from clio_agent.gact import connectors_service as service
from clio_agent.gact.routes.mcp_configuration import _probe_user_mcp_server_result
from clio_agent.tools import mount_failures
from clio_agent.tools.mcp_config import LauncherNotFound

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "connectors"


def _entry_with_requires() -> Any:
    catalog = Catalog()
    load_folder(FIXTURES, catalog)
    return catalog.entries["fixture-desktop-any"]


@pytest.mark.parametrize("command", [r"C:\no\such\driver.exe", "/no/such/driver"])
def test_a_command_that_names_no_file_has_a_typed_error_with_its_path(
    command: str, tmp_path: Path
) -> None:
    spec = {"transport": "stdio", "command": command, "args": []}
    tools, detail, structured = asyncio.run(_probe_user_mcp_server_result(spec))
    assert tools == [] and detail
    assert structured is not None
    assert structured["code"] == "launcher_missing"
    assert structured["detail"] == command
    assert structured["message"] == f"There is no file at {command}."

    found = _entry_with_requires()
    row = service.unreachable_error(found, spec, detail, structured)
    assert row["code"] == "launcher_missing"
    assert row["detail"] == command
    assert row["message"] == f"There is no file at {command}. {found.requires}"
    assert "MCPSpawnError" not in row["message"] and "PATH" not in row["message"]


def test_the_mount_failure_the_agent_reads_carries_the_reason(tmp_path: Path) -> None:
    root = str(tmp_path)
    command = "/no/such/driver"
    mount_failures.record(root, "driver", LauncherNotFound("not found", command=command))
    try:
        note = mount_failures.note(root, ["driver_click"])
    finally:
        mount_failures.clear(root, "driver")
    assert "launcher_missing" in note and command in note
