"""The agent's whole-file write, as another program that reads the file meets it."""

from __future__ import annotations

import asyncio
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
