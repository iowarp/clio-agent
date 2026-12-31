"""Journey: rewind past a message and find nothing of it in the live reads or an export.

Drives a real ``clio-agent serve`` over HTTP with the scripted model. The first turn opens a
study and leaves a command running in the background, so the conversation's assignment stays
open. The second message is admitted to that same assignment, and its turn writes to the
study. After the rewind to that message, its words and what its turn wrote must be gone from
the task reads, the science log and every form of the export.
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

import httpx
import pytest
from conftest import Clio, part_text, wait_for

from clio_agent.gact.session_export_pieces import parse_pieces_from_html

pytestmark = pytest.mark.e2e

_KEPT = "KEPTSTUDYQUESTION"
_REMOVED = "REMOVEDGUESS"


def _call(tool_count: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "when": {"tool_count": tool_count},
        "reply": {"calls": [{"name": name, "arguments": arguments}]},
    }


def _say(clio: Clio, client: Any, sid: str, prompt: str, answer: str) -> None:
    client.messages.post(sid, prompt)

    def answered() -> bool:
        return client.sessions.get(sid).status == "idle" and any(
            message.role == "assistant" and any(answer in part_text(part) for part in message.parts)
            for message in client.messages.list(sid)
        )

    try:
        wait_for(answered, 180, f"the answer {answer!r}", step=0.5)
    except pytest.fail.Exception as exc:
        pytest.fail(f"{exc}{clio.explain()}")


def _export(clio: Clio, sid: str, mode: str) -> dict[str, bytes]:
    """The files of an export (a ZIP's members, or a page and its compressed pieces)."""
    response = httpx.get(
        f"{clio.url}/v1/sessions/{sid}/export",
        params={"mode": mode},
        headers={"Authorization": f"Bearer {clio.token}"},
        timeout=90,
    )
    response.raise_for_status()
    if mode == "transcript":
        return {"page": response.content, **parse_pieces_from_html(response.text)}
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


# Boots the shared server on first use and drives two turns, one with a background command.
@pytest.mark.timeout(600)
def test_rewound_message_leaves_no_trace_in_reads_or_exports(clio: Clio) -> None:
    clio.model.play(
        [
            _call(0, "search_tools", {"query": "select:log_entry,set_status,bash"}),
            _call(1, "log_entry", {"type": "question", "fields": {"statement": _KEPT}}),
            _call(2, "bash", {"command": "sleep 300", "background": True}),
        ],
        default={"text": "Study opened."},
    )
    with clio.client() as client:
        sid = client.sessions.create(title="Rewind", approval_mode="bypass").id
        _say(clio, client, sid, "Open the study.", "Study opened.")
        clio.model.play(
            [
                _call(
                    3,
                    "log_entry",
                    {
                        "type": "hypothesis",
                        "fields": {"claim": _REMOVED, "refuting_prediction": "It does not."},
                        "links": {"question": "{{tool_json:log_entry:0.id}}"},
                    },
                ),
                _call(
                    4,
                    "set_status",
                    {
                        "entry_id": "{{tool_json:log_entry:1.id}}",
                        "status": "refuted",
                        "reason": _REMOVED,
                    },
                ),
            ],
            default={"text": "Guess recorded."},
        )
        _say(clio, client, sid, f"Try the guess {_REMOVED}.", "Guess recorded.")

        def reads() -> dict[str, str]:
            tasks = clio.get(f"/v1/sessions/{sid}/tasks/query")
            root = next(row["handle"] for row in tasks["tasks"] if row["kind"] == "Session")
            log = clio.get(f"/v1/sessions/{sid}/export")["plugins"]["science-log"]["data"]
            one = clio.get(f"/v1/agent-tasks/{root}")
            return {
                name: json.dumps(v) for name, v in (("tasks", tasks), ("task", one), ("log", log))
            }

        try:
            before = reads()
            assert all(_REMOVED in text for text in before.values()), before
            target = next(
                message.id
                for message in client.messages.list(sid)
                if message.role == "user" and any(_REMOVED in part_text(p) for p in message.parts)
            )
            clio.post(f"/v1/sessions/{sid}/rewind", {"message_id": target, "include_target": True})
            after = reads()
            assert _KEPT in after["log"]
            assert not [name for name, text in after.items() if _REMOVED in text]
            assert _REMOVED not in json.dumps(clio.get(f"/v1/sessions/{sid}/export"))
            for mode in ("transcript", "effects"):
                files = _export(clio, sid, mode)
                assert any(_KEPT.encode() in content for content in files.values())
                assert not [name for name, data in files.items() if _REMOVED.encode() in data]
        finally:
            running = [
                row["handle"]
                for row in clio.get(f"/v1/sessions/{sid}/tasks/query")["tasks"]
                if row["kind"] == "Shell"
            ]
            clio.post(f"/v1/sessions/{sid}/tasks/cancel", {"tasks": running})
