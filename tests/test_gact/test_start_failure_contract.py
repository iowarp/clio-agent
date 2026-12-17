"""A server that cannot start says why, in typed words (HS5, DC5).

Each system error recorded here is one the operating system documents as a refusal to run
a file; the recognition gives ``blocked_by_system_policy`` and a message that names the
file. An ordinary permission error and a missing file are not that reason. A command that
names no file carries its own typed code, the path, and the entry's ``requires`` words, on
the connector row's error, the conversation's mount failure and the preparation reason.
"""

from __future__ import annotations

import asyncio
import errno
from pathlib import Path
from typing import Any

import pytest

from clio_agent.connectors.entries import Catalog, load_folder
from clio_agent.gact import connectors_service as service
from clio_agent.gact.routes.mcp_configuration import _probe_user_mcp_server_result
from clio_agent.tools import mcp_prepare, mount_failures, start_failure, system_policy

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "connectors"
PROGRAM = r"C:\Program Files\Driver\driver.exe"


class _WindowsError(OSError):
    """A process-creation failure as Windows reports it: ``winerror`` set."""

    def __init__(self, winerror: int, filename: str | None = None) -> None:
        super().__init__(errno.EACCES, "refused", filename)
        self.winerror = winerror


@pytest.mark.parametrize(
    ("winerror", "name"),
    [
        (4551, "ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION"),
        (1260, "ERROR_ACCESS_DISABLED_BY_POLICY"),
        (225, "ERROR_VIRUS_INFECTED"),
    ],
)
def test_a_documented_windows_refusal_is_blocked_by_system_policy(winerror: int, name: str) -> None:
    exc = _WindowsError(winerror)
    assert system_policy.refusal(exc, PROGRAM, platform="win32") is not None
    assert name in system_policy.WINDOWS_REFUSALS.values()

    wrapped = ExceptionGroup("connect", [RuntimeError("closed")])
    wrapped.exceptions[0].__cause__ = exc
    system_policy.attach(
        wrapped, PROGRAM, platform="win32"
    )  # what the transport does where it first catches it
    typed = start_failure.describe(wrapped)
    assert typed is not None
    assert typed.code == "blocked_by_system_policy"
    assert typed.detail == PROGRAM
    assert PROGRAM in typed.message
    assert "security policy" in typed.message and "cannot override" in typed.message
    assert "Error" not in typed.message and "Traceback" not in typed.message
    assert mcp_prepare.classify(wrapped, mcp_prepare.PHASE_LAUNCH) == "blocked_by_system_policy"
    assert "blocked_by_system_policy" in mcp_prepare.PREPARE_REASONS


@pytest.mark.parametrize(
    "exc",
    [
        PermissionError(errno.EACCES, "Permission denied", PROGRAM),
        FileNotFoundError(errno.ENOENT, "No such file", PROGRAM),
        _WindowsError(5, PROGRAM),  # ERROR_ACCESS_DENIED: an ordinary permission error
        _WindowsError(193, PROGRAM),  # ERROR_BAD_EXE_FORMAT
        _WindowsError(226, PROGRAM),  # ERROR_VIRUS_DELETED: the file is gone
        _WindowsError(4550, PROGRAM),
        _WindowsError(1261, PROGRAM),  # not a policy refusal (Itanium register error)
        RuntimeError("blocked by policy"),  # words are never read
    ],
)
def test_ordinary_errors_are_not_a_policy_refusal(exc: BaseException) -> None:
    assert system_policy.refusal(exc, PROGRAM, platform="win32") is None
    assert system_policy.find(exc) is None
    assert start_failure.describe(exc) is None
    assert mcp_prepare.classify(exc, mcp_prepare.PHASE_LAUNCH) != "blocked_by_system_policy"


def test_a_windows_code_is_not_read_on_another_system() -> None:
    assert system_policy.refusal(_WindowsError(4551), PROGRAM, platform="linux") is None


def test_macos_refuses_only_a_quarantined_file_with_eperm() -> None:
    path = "/Users/a/Downloads/driver"
    refused = OSError(errno.EPERM, "Operation not permitted", path)
    denied = PermissionError(errno.EACCES, "Permission denied", path)

    def yes(_path: str) -> bool:
        return True

    def no(_path: str) -> bool:
        return False

    found = system_policy.refusal(refused, platform="darwin", has_quarantine=yes)
    assert found is not None and found.path == path
    assert system_policy.refusal(refused, platform="darwin", has_quarantine=no) is None
    assert system_policy.refusal(denied, platform="darwin", has_quarantine=yes) is None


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
    refused = _WindowsError(4551)
    system_policy.attach(refused, PROGRAM, platform="win32")
    mount_failures.record(root, "driver", refused)
    try:
        note = mount_failures.note(root, ["driver_click"])
    finally:
        mount_failures.clear(root, "driver")
    assert "blocked_by_system_policy" in note and PROGRAM in note
