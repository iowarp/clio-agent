"""The timeline of a recorded conversation, whose JSON readers of runs keep.

``tests/fixtures/turn_timeline/conversation.json`` is a conversation with the scripted
model: a script written, read twice, then written whole again to change one digit, with a
person asked before each write.
"""

from __future__ import annotations

import json
from pathlib import Path

from clio_agent.gact.turn_timeline import build_timeline, render_timeline

FIXTURES = Path(__file__).parents[1] / "fixtures" / "turn_timeline"


def test_a_recorded_conversation_gives_the_same_timeline() -> None:
    record = json.loads((FIXTURES / "conversation.json").read_text(encoding="utf-8"))
    expected = json.loads((FIXTURES / "timeline.json").read_text(encoding="utf-8"))
    timeline = build_timeline(record["messages"], record["semantic_events"])
    assert timeline == expected

    summary = timeline["turns"][0]["summary"]
    again = summary["repeated_arguments"][0]
    assert again["tool"] == "fs_write_file" and again["share"] > 0.95
    assert [row["tool"] for row in summary["called_again"]] == ["fs_read_file"]
    parts = [summary[f"{name}_s"] for name in ("model", "tools", "person", "agents", "other")]
    assert abs(sum(parts) - summary["elapsed_s"]) < 0.5 and summary["person_s"] > 2
    assert "Written again:" in render_timeline(timeline)

    # A record without the trace still has a timeline, and says how it got the model's time.
    bare = build_timeline(record["messages"])["turns"][0]["summary"]
    assert (bare["model_time"], summary["model_time"]) == ("between_steps", "recorded")
    assert bare["model_s"] >= summary["model_s"] and bare["output_tokens"] is None
