"""The access decisions that open a check scope really read the ledger once.

``check_scope`` only pays off where a decision is wrapped in it: the permission gate's
folder check (``gact.folder_access.requested_folders``) and the filesystem tools
(``tools.servers.fs_server``). These count the ledger reads one such decision makes.
``checked`` refuses a coroutine function: the scope would close when the coroutine is
created, before any of its reads.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from clio_agent.runtime import check_scope, storage_access
from tests._config_layer import set_config
from tests._read_rules import turn_off_read_anywhere


def _count_ledger_reads(
    monkeypatch: pytest.MonkeyPatch, records: list[dict[str, Any]] | None = None
) -> list[int]:
    reads: list[int] = []

    def read() -> list[dict[str, Any]]:
        reads.append(1)
        return list(records or [])

    monkeypatch.setattr(storage_access, "_read_source_records", read)
    return reads


def _two_permitted_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Two permitted folders and reading anywhere off, so a read elsewhere is a decision.

    A path no read rule allows is checked against each permitted folder's approved source
    copies (``FileAccessPolicy.allows_source_read``): one ledger read per folder unless the
    decision holds a check scope.
    """
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    set_config("tools.file_policy.allowed_roots", [str(first), str(second)])
    turn_off_read_anywhere(monkeypatch, tmp_path)
    return first, second


def test_the_gates_folder_check_reads_the_ledger_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SABOTAGE: drop ``@checked`` from ``requested_folders`` and it reads it per folder."""
    from clio_agent.gact.folder_access import requested_folders

    _two_permitted_folders(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "notes.txt").write_text("x", encoding="utf-8")
    reads = _count_ledger_reads(monkeypatch)
    assert requested_folders("fs_read_file", {"path": str(elsewhere / "notes.txt")}) == [
        str(elsewhere.resolve())
    ]
    assert len(reads) == 1


def test_a_filesystem_tool_reads_the_ledger_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SABOTAGE: drop ``@checked`` from ``fs_server.list_directory`` and one listing reads
    it more than once."""
    from clio_agent.tools.servers.fs_server import list_directory

    _first, second = _two_permitted_folders(tmp_path, monkeypatch)
    copy = tmp_path / "source-copy"
    copy.mkdir()
    for name in ("a.txt", "b.txt"):
        (copy / name).write_text(name, encoding="utf-8")
    # An approved copy of a connected source for the second folder: readable from there.
    record = {
        "workspace_root": str(second),
        "source": {"id": "source-1", "local_path": str(copy), "materialization": "ready"},
    }
    reads = _count_ledger_reads(monkeypatch, [record])
    listing = list_directory(str(copy))
    assert {entry["name"] for entry in listing["entries"]} >= {"a.txt", "b.txt"}
    assert len(reads) == 1


def test_checked_refuses_a_coroutine_function() -> None:
    """SABOTAGE: drop the coroutine check in ``checked`` and this decorates silently."""

    async def decide() -> None:
        return None

    with pytest.raises(TypeError, match="coroutine"):
        check_scope.checked(decide)
