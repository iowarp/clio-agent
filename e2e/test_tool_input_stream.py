"""Journey: a person watches the agent write a file.

The text shows in the conversation while the model writes it, line by line, and becomes the row
of the call. A client that comes late gets all of it. The file on disk is what the model wrote
in the end; a call that was stopped, or whose text is no JSON, writes nothing.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
from conftest import BUSY, Clio, wait_for

pytestmark = pytest.mark.e2e

SCRIPT = "".join(f'print("step {n} of \\"scan\\"", "\\t°")\n' for n in range(400))
CUT = '{"path": "cut.py", "content": "print(1)\\nprint('


class Watcher:
    """What one connected client is sent of a conversation."""

    def __init__(self, clio: Clio, session: str) -> None:
        self.frames: list[dict[str, Any]] = []
        self._address = f"{clio.url}/v1/sessions/{session}/events"
        self._headers = {**clio._headers(), "Accept": "text/event-stream"}
        self.over = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        with httpx.stream("GET", self._address, headers=self._headers, timeout=None) as reply:
            for line in reply.iter_lines():
                if self.over.is_set():
                    return
                if line.startswith("data:"):
                    self.frames.append(json.loads(line[5:]))

    def writing(self) -> list[dict[str, Any]]:
        return [f["payload"] for f in self.frames if f["type"] == "tool.input.delta"]

    def text(self) -> str:
        """The content written so far, put together as a client does."""

        text = ""
        for payload in self.writing():
            for row in payload["fields"]:
                if row["path"] == ["content"]:
                    assert row["offset"] <= len(text), "a client missed a piece"
                    text = text[: row["offset"]] + row["text"]
        return text


@contextmanager
def watched(clio: Clio, session: str) -> Iterator[Watcher]:
    watcher = Watcher(clio, session)
    try:
        yield watcher
    finally:
        watcher.over.set()


def test_a_file_shows_while_it_is_written(clio: Clio) -> None:
    def writes(user: str, arguments: Any, seconds: float) -> list[dict[str, Any]]:
        call = {"name": "fs_write_file", "arguments": arguments}
        reply = {"text": "Writing it.", "calls": [call], "typing_s": seconds}
        return [
            {"when": {"user": user, "step": 0}, "reply": reply},
            {"when": {"user": user}, "reply": {"text": "Done: {{tool_result}}"}},
        ]

    clio.model.play(
        [
            *writes("the scan", {"path": "scan.py", "content": SCRIPT}, 6),
            *writes("cut short", CUT, 1),
            *writes("that I stop", {"path": "stopped.py", "content": SCRIPT}, 60),
        ]
    )
    sid = clio.post("/v1/sessions", {"title": "Files", "approval_mode": "bypass"})["id"]

    def say(text: str) -> None:
        with clio.client() as client:
            client.messages.post(sid, text)

    def rests() -> bool:
        return clio.get(f"/v1/sessions/{sid}")["status"] not in BUSY

    def rows() -> list[dict[str, Any]]:
        """The calls of the conversation's record."""

        listed = clio.get(f"/v1/sessions/{sid}/messages")["messages"]
        return [p for m in listed for p in m["parts"] if p["type"] == "tool_call"]

    with watched(clio, sid) as early:
        wait_for(lambda: early.frames, 30, "the stream")
        say("Write the scan.")
        wait_for(lambda: early.text().count("\n") > 50, 60, "the first lines")
        assert not (clio.workspace / "scan.py").exists()
        assert rows() == []  # what is only being written is on no record
        listed = clio.get(f"/v1/sessions/{sid}/messages")["messages"]
        assert "Writing it." in [p.get("text") for m in listed for p in m["parts"]]
        with watched(clio, sid) as late:
            wait_for(lambda: len(late.text()) > 1000, 30, "the lines written before it came")
            assert SCRIPT.startswith(late.text())
            wait_for(rests, 60, f"the turn to end{clio.explain()}")
        assert early.text() == late.text() == SCRIPT
        assert (clio.workspace / "scan.py").read_text(encoding="utf-8") == SCRIPT
        (row,) = rows()
        seen = early.writing()
        assert {payload["call_id"] for payload in seen} == {row["call_id"]}
        assert seen[-1]["state"] == "written"
        assert 10 < len(seen) < 6 / 0.05 * 1.5, "one event for each beat, not for each piece"

        # Broken JSON never reaches the tool, and the agent and the person are told.
        say("Write the one that is cut short.")
        wait_for(lambda: len(rows()) == 2 and rests(), 60, f"the cut call{clio.explain()}")
        assert not (clio.workspace / "cut.py").exists()
        wrote, failed = [f for f in early.frames if f["type"] == "tool.call.completed"]
        assert wrote["payload"]["ok"] and not failed["payload"]["ok"]
        assert "not valid JSON" in json.dumps(failed), failed

        say("Write the one that I stop.")
        wait_for(lambda: "stopped.py" in json.dumps(early.writing()), 60, "the third file")
        clio.post(f"/v1/sessions/{sid}/cancel", {})
        wait_for(rests, 60, "the stop")
        wait_for(lambda: early.writing()[-1]["state"] == "stopped", 10, "the end of the writing")
        assert early.writing()[-1]["reason"] == "cancelled"
        assert not (clio.workspace / "stopped.py").exists()
        assert len(rows()) == 2
