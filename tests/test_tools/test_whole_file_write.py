"""The agent's whole-file write, as another program that reads the file meets it."""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path

import pytest
from fastmcp import Client

from clio_agent.tools.servers.fs_server import fs_server


def test_a_reader_never_meets_a_part_of_a_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(project))
    script = project / "run.sh"
    versions = [letter * 400_000 for letter in "ab"]
    script.write_text(versions[0], encoding="utf-8")
    script.chmod(0o750)
    mode = script.stat().st_mode
    stop = threading.Event()
    wrong: list[int] = []

    def read() -> None:
        while not stop.is_set():
            if (found := script.read_text(encoding="utf-8")) not in versions:
                wrong.append(len(found))

    async def write() -> None:
        async with Client(fs_server) as client:
            for turn in range(40):
                await client.call_tool(
                    "write_file", {"path": str(script), "content": versions[turn % 2]}
                )

    reader = threading.Thread(target=read)
    reader.start()
    try:
        asyncio.run(write())
    finally:
        stop.set()
        reader.join()
    assert wrong == []
    assert script.stat().st_mode == mode
    assert [path.name for path in project.iterdir()] == ["run.sh"]


def test_a_file_in_a_folder_that_takes_no_new_file_is_written_and_said_to_be_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "mine.txt").write_text("the old and longer text", encoding="utf-8")
    (folder / "closed.txt").write_text("old", encoding="utf-8")
    (folder / "closed.txt").chmod(0o444)
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(folder))

    async def write(name: str) -> tuple[bool, dict[str, object]]:
        async with Client(fs_server) as client:
            result = await client.call_tool(
                "write_file",
                {"path": str(folder / name), "content": "new"},
                raise_on_error=False,
            )
            return result.is_error, result.structured_content or {}

    folder.chmod(0o555)
    try:
        if os.name == "nt" or os.access(folder, os.W_OK):
            pytest.skip("this account is not refused by a folder's mode, as root is not")
        failed, record = asyncio.run(write("mine.txt"))
        refused, _ = asyncio.run(write("closed.txt"))
    finally:
        folder.chmod(0o755)
    assert not failed
    notes = record["notes"]
    assert isinstance(notes, list)
    assert [note["reason"] for note in notes] == ["written_in_place"]
    assert refused
    held = {path.name: path.read_text(encoding="utf-8") for path in folder.iterdir()}
    assert held == {"mine.txt": "new", "closed.txt": "old"}
