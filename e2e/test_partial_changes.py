"""Journey: a small fix costs a small call, and the timeline of the turn shows it.

A widget is refused for one wrong property. The agent sends that property, not the widget
again; then it changes one sentence of it, and one todo of its list. The person sees the
widget with both changes, and ``GET /v1/sessions/{sid}/timeline`` says what each call cost.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import BUSY, Clio, wait_for

pytestmark = pytest.mark.e2e

CATALOG = "https://iowarp.ai/a2ui/catalogs/clio-workspace/v1"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
NOTE = "The pattern has six peaks above the background. " * 30 + "The lattice constant is 4.15 A."
WIDGET = {
    "surface_id": "scan",
    "components": [
        {"id": "root", "component": "Column", "children": ["note", "plot"]},
        {"id": "note", "component": "Text", "text": NOTE},
        {"id": "plot", "component": "Image", "url": "plot.png", "altText": "Intensity"},
    ],
}
FIX = [
    {"id": "plot", "path": "/altText", "delete": True},
    {"id": "plot", "path": "/description", "value": "Intensity against angle"},
]
SENTENCE = [
    {"id": "note", "path": "/text", "old_string": "is 4.15 A", "new_string": "is 4.157 A"},
]
TODOS = [
    {"content": "Read the scan", "status": "in_progress"},
    {"content": "Show the pattern", "status": "pending"},
]


def _call(name: str, **arguments: Any) -> dict[str, Any]:
    return {"name": name, "arguments": arguments}


def test_a_fix_sends_only_the_fix_and_the_timeline_shows_it(clio: Clio) -> None:
    (Path(clio.workspace) / "plot.png").write_bytes(base64.b64decode(PNG))
    tools = "select:create_a2ui_surface,update_a2ui_components"
    steps = [
        [_call("write_todos", todos=TODOS), _call("search_tools", query=tools)],
        [_call("create_a2ui_surface", **WIDGET)],
        [_call("update_a2ui_components", surface_id="scan", changes=FIX)],
        [_call("update_a2ui_components", surface_id="scan", changes=SENTENCE)],
        [_call("write_todos", changes=[{"item": 1, "status": "completed"}])],
    ]
    clio.model.play(
        [
            {"when": {"user": "show the scan", "step": n}, "reply": {"text": "On it.", "calls": c}}
            for n, c in enumerate(steps)
        ]
        + [{"when": {"user": "show the scan"}, "reply": {"text": "There it is."}}]
    )
    sid = clio.post("/v1/sessions", {"title": "Scan", "approval_mode": "bypass"})["id"]
    message = {
        "parts": [{"type": "text", "text": "Please show the scan."}],
        "metadata": {"a2uiClientCapabilities": {"v0.9": {"supportedCatalogIds": [CATALOG]}}},
    }

    def accepted() -> bool:
        try:
            clio.post(f"/v1/sessions/{sid}/messages", message)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 503:  # its services are still starting
                raise
            return False
        return True

    wait_for(accepted, 60, "the server to take the message")

    def answered() -> bool:
        texts = [
            part.get("text") or ""
            for message in clio.get(f"/v1/sessions/{sid}/messages")["messages"]
            for part in message["parts"]
        ]
        return "There it is." in texts and clio.get(f"/v1/sessions/{sid}")["status"] not in BUSY

    wait_for(answered, 120, "the answer")

    surfaces = clio.get(f"/v1/sessions/{sid}/a2ui/surfaces")["surfaces"]
    shown = {
        row["id"]: row
        for message in surfaces[0]["messages"]
        for row in (message.get("updateComponents") or {}).get("components", [])
    }
    assert shown["note"]["text"] == NOTE.replace("4.15 A", "4.157 A"), clio.explain()
    assert shown["plot"]["description"] == "Intensity against angle"
    assert shown["plot"]["url"].startswith("artifact://") and "altText" not in shown["plot"]
    todos = clio.get(f"/v1/sessions/{sid}")["metadata"]["todos"]
    assert [row["status"] for row in todos] == ["completed", "pending"]

    timeline = clio.get(f"/v1/sessions/{sid}/timeline")
    (turn,) = timeline["turns"]
    calls = [call for step in turn["steps"] for call in step["calls"]]
    sizes = [
        (call["tool"], call["state"], call["argument_chars"])
        for call in calls
        if "a2ui" in call["tool"]
    ]
    assert [(tool, state) for tool, state, _ in sizes] == [
        ("create_a2ui_surface", "failed"),
        ("update_a2ui_components", "completed"),
        ("update_a2ui_components", "completed"),
    ], clio.explain()
    assert sizes[0][2] > 1500 and max(sizes[1][2], sizes[2][2]) < 250
    # The person's row shows the passage that changed, not the widget's definition.
    changed = next(call["call_id"] for call in calls if call["argument_chars"] == sizes[2][2])
    row = clio.get(f"/v1/sessions/{sid}/tools?ids={changed}")["tools"][0]["presentation"]
    diff = next(block["text"] for block in row["blocks"] if block["type"] == "diff")
    assert "-is 4.15 A" in diff and "+is 4.157 A" in diff and len(diff) < 200
    assert row["status"] == "succeeded", row
    summary = turn["summary"]
    assert (timeline["model_calls"], summary["model_time"]) == ("recorded", "recorded")
    assert summary["steps"] == 6 and summary["repeated_arguments"] == []
    assert [row["tool"] for row in summary["largest_arguments"]] == ["create_a2ui_surface"]
