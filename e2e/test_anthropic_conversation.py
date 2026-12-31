"""Journey: a conversation on the Anthropic API only grows, whatever happens in it.

A current Claude model takes back what it thought only when the system prompt, the tools and the
earlier messages are the ones it thought it after; else the API refuses the request or leaves the
thought out. The model here is scripted and answers the Messages API with signed thinking blocks.
Every request body is kept, and each one is compared with the one before it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import BUSY, Clio, scripted, wait_for

# Boots its own server (clio-core daemon included) twice and runs nine turns.
pytestmark = [pytest.mark.e2e, pytest.mark.timeout(900)]

OPUS, SONNET = "claude-opus-5-6", "claude-sonnet-5-5"
PLUGIN = '''\
from clio import On, Plugin, Power, hook, tool


@tool(read_only=True)
def count_notes(text: str) -> str:
    """Counts the notes in a text."""
    return f"There are {text.count('note')}"


@hook(On.before_model, title="Bench clock", may=Power.change)
def tell(ev):
    """Tells the model of each request, and of that one only, what the clock shows."""
    return hook.change(view=ev.view.append("developer", f"Clock: {len(ev.view.messages)}."))


class LabNotes(Plugin):
    """Counts notes."""

    tools = [count_notes]
    hooks = [tell]
'''


def call(name: str, **arguments: Any) -> dict[str, Any]:
    return {"calls": [{"name": name, "arguments": arguments}]}


def turn(user: str, *steps: dict[str, Any], then: str) -> list[dict[str, Any]]:
    rules = [{"when": {"user": user, "step": n}, "reply": step} for n, step in enumerate(steps)]
    return [*rules, {"when": {"user": user}, "reply": {"text": then}}]


def todos(first: str, second: str) -> dict[str, Any]:
    rows = [{"content": "one", "status": first}, {"content": "two", "status": second}]
    return call("write_todos", todos=rows)


def bare(body: dict[str, Any]) -> list[Any]:
    """The messages of a request without its cache marks, which are no content."""

    text = json.dumps(body["messages"])
    return json.loads(text.replace(', "cache_control": {"type": "ephemeral"}', ""))


def thoughts(body: dict[str, Any]) -> list[dict[str, Any]]:
    rows = [m["content"] for m in body["messages"] if m["role"] == "assistant"]
    return [block for row in rows for block in row if block["type"] == "thinking"]


def told(body: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    """The blocks of ``kind`` in the system messages of a request."""

    rows = [m["content"] for m in body["messages"] if m["role"] == "system"]
    return [b for row in rows if isinstance(row, list) for b in row if b["type"] == kind]


def test_nothing_already_sent_changes(
    own_clio: Callable[..., Clio], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[dict[str, Any]] = []
    answer, listed = scripted.Handler._messages, scripted.Handler._json

    def keep(handler: Any, body: dict[str, Any]) -> None:
        if body.get("tools"):  # a request of the conversation, not one for a title or a summary
            sent.append({**body, "beta": handler.headers.get("anthropic-beta") or ""})
        answer(handler, body)

    def models(handler: Any, status: int, payload: dict[str, Any]) -> None:
        if payload.get("object") == "list":
            rows = [{**payload["data"][0], "id": name} for name in (OPUS, SONNET)]
            payload = {**payload, "data": rows}
        listed(handler, status, payload)

    monkeypatch.setattr(scripted.Handler, "_messages", keep)
    monkeypatch.setattr(scripted.Handler, "_json", models)

    clio = own_clio()
    clio.extra_env |= {
        "CLIO_LM_PROVIDER": "anthropic",
        "CLIO_LM_MODEL": OPUS,
        "ANTHROPIC_API_KEY": "scripted",
        "ANTHROPIC_AUTH_TOKEN": "",
    }
    clio.model.play(
        [
            *turn(
                "load a tool",
                call("search_tools", query="select:make_plugin"),
                call("search_tools", query="select:plugin_files"),
                then="Loaded.",
            ),
            *turn("list the work", todos("in_progress", "pending"), then="Listed."),
            *turn("change the list", todos("completed", "in_progress"), then="Changed."),
            *turn(
                "count them",
                call("search_tools", query="select:count_notes"),
                call("count_notes", text="note, note"),
                then="Two.",
            ),
            *turn("go on", todos("completed", "completed"), then="Went on."),
            {
                "when": {"user": "what is left"},
                "reply": {
                    "text": "Nothing.",
                    "input_transformations": [
                        {
                            "type": "thinking_dropped",
                            "path": "messages.2.content.0",
                            "reason": "prefix_binding_mismatch",
                        }
                    ],
                },
            },
            {"when": {"user": "being compacted"}, "reply": {"text": "The work so far, in short."}},
        ]
    )
    clio.start()

    def patch(path: str, body: dict[str, Any]) -> None:
        address = f"{clio.url}/v1/sessions/{sid}{path}"
        done = httpx.patch(address, json=body, headers=clio._headers(), timeout=120)
        assert done.status_code == 200, done.text

    def say(text: str) -> dict[str, Any]:
        """One turn; the message the person gets."""

        def answers() -> list[dict[str, Any]]:
            rows = clio.get(f"/v1/sessions/{sid}/messages")["messages"]
            return [m for m in rows if m["role"] == "assistant" and m.get("stop_reason")]

        before = len(answers())
        clio.post(
            f"/v1/sessions/{sid}/messages",
            {"parts": [{"type": "text", "text": text}]},
            timeout=120,
        )
        wait_for(
            lambda: (
                len(answers()) > before and clio.get(f"/v1/sessions/{sid}")["status"] not in BUSY
            ),
            240,
            f"the turn {text!r} to end{clio.explain()}",
        )
        newest = max(answers(), key=lambda m: m["created_at"])
        assert newest["stop_reason"] != "error", newest
        return newest

    on = {"provider_id": "anthropic", "model_id": OPUS}
    created = {"workspace_id": "ws_default", "approval_mode": "bypass", "model": on}
    sid = clio.post("/v1/sessions", created, timeout=120)["id"]

    say("Please load a tool.")
    say("Please list the work.")
    say("Please change the list.")

    # A plugin with a tool nobody knew of and a behavior, accepted in the conversation.
    file = Path(clio.get("/v1/plugins/mine", timeout=120)["folders"]["personal"]) / "lab_notes.py"
    file.parent.mkdir(exist_ok=True)
    file.write_text(PLUGIN, encoding="utf-8")
    (row,) = clio.get("/v1/plugins/mine", timeout=120)["plugins"]
    accepted = {"ref": row["ref"], "version": row["waiting"]["version"]}
    clio.post("/v1/plugins/mine/accept", accepted, timeout=120)
    patch("/agent", {})
    say("Please count them.")

    clio.stop()
    clio.start()
    say("Please go on.")

    clio.get("/v1/provider-catalog?provider=anthropic&refresh=true", timeout=120)
    patch("", {"model": {**on, "model_id": SONNET}})
    say("Please go on once more.")
    patch("", {"model": on})
    warned = say("Please say what is left.")

    # What was sent is the start of all that is sent later: the prompt, the tools, the messages.
    for number, (one, next_one) in enumerate(zip(sent, sent[1:], strict=False)):
        where = f"request {number} to {number + 1}"
        assert one["system"] == next_one["system"] and one["tools"] == next_one["tools"], where
        assert bare(next_one)[: len(one["messages"])] == bare(one), where
        assert len(thoughts(next_one)) == number + 1, where  # each with its signature
    whole = sent[-1]
    assert {body["model"] for body in sent} == {OPUS, SONNET}
    assert all(block["signature"].startswith("sig-") for block in thoughts(whole))

    # Every tool sends its arguments as they are written, wherever it is defined.
    defined = [block["tool"].get("definition") for block in told(whole, "tool_addition")]
    assert all(tool["eager_input_streaming"] for tool in [*whole["tools"], *filter(None, defined)])

    # Tools are offered where they were loaded: by name, and by definition when they are new.
    offered = [block["tool"] for block in told(whole, "tool_addition")]
    assert [t["name"] for t in offered if "name" in t] == ["make_plugin", "plugin_files"]
    assert "count_notes" in [t["definition"]["name"] for t in offered if "definition" in t]
    assert "count_notes" not in [tool["name"] for tool in whole["tools"]]
    # The prompt names the new plugin, and only what differs of it was sent.
    (first, *_) = told(whole, "text")
    assert (
        "lab-notes" in first["text"] and len(first["text"]) < len(json.dumps(whole["system"])) / 4
    )
    # What the behavior said for one request is there for that one, and stays where it was.
    clocks = [m for m in whole["messages"] if m.get("clear_at") == "next_user_message"]
    counting = json.dumps("Please count them.")
    assert len(clocks) == sum(counting in json.dumps(body["messages"]) for body in sent)
    assert whole["beta"].split(",") == [
        "thinking-binding-controls-2026-08-01",
        "inline-tools-2026-09-15",
        "mid-conversation-system-clear-at-2026-08-21",
    ]

    # A thought the API still left out is no failed turn, and it is told.
    assert whole["thinking"]["block_binding"] == {"prefix_mismatch_behavior": "drop_block"}
    (degraded,) = warned["metadata"]["stream_degradations"]
    assert degraded["reason"] == "thinking_dropped_history_changed", warned["metadata"]

    # A compaction starts anew: no thought from before it is sent, and it grows from there.
    clio.post(f"/v1/sessions/{sid}/compact", {}, timeout=120)
    count = len(sent)
    say("Please go on after that.")
    after = sent[count:]
    assert thoughts(after[0]) == [], clio.explain()
    assert after[0]["tools"] == after[1]["tools"] and after[0]["system"] == after[1]["system"]
    assert bare(after[1])[: len(after[0]["messages"])] == bare(after[0])
