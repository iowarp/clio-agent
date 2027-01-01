"""Journey: a script's hooks shape what the model is sent, which model answers and its reply.

A real server and the scripted model, which here lists a second model and can fail. What was
sent is read whole, as the model's server got it; what the person saw is read from the event
stream. The model is told what to call, so this shows the mechanism, not judgement.
"""

from __future__ import annotations

import json
import struct
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import MODEL_ID, Clio, part_text, scripted, walk_parts

from clio import HookEvent, LMStudio, On, Power, Shows, hook
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent

# Boots one real server (clio-core daemon included) before the first run.
pytestmark = [pytest.mark.e2e, pytest.mark.timeout(600)]

SMALL = "clio-small"
ID = "P123456"


@pytest.fixture
def bodies(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every request body, whole. A message that says "it breaks" is an error for the first model."""

    got: list[dict[str, Any]] = []
    answer, listed = scripted.Handler._complete, scripted.Handler._json

    def complete(handler: Any, body: dict[str, Any]) -> None:
        got.append(body)
        said = [json.dumps(row) for row in body["messages"] if row["role"] == "user"]
        if "it breaks" in said[-1] and body["model"] != SMALL:
            handler._json(400, {"error": {"message": "the scripted model broke"}})
            return
        answer(handler, body)

    def two_models(handler: Any, status: int, payload: dict[str, Any]) -> None:
        for key in ("data", "models"):
            if rows := payload.get(key):
                other = json.loads(json.dumps(rows[0]).replace(MODEL_ID, SMALL))
                payload = {**payload, key: [*rows, other]}
        listed(handler, status, payload)

    monkeypatch.setattr(scripted.Handler, "_complete", complete)
    monkeypatch.setattr(scripted.Handler, "_json", two_models)
    return got


@pytest.fixture
def target(bodies: list[dict[str, Any]], clio: Clio) -> Iterator[Remote]:
    on = Remote(clio.url, token=clio.token)
    # The person saved where this server is, so CLIO knows the models it lists.
    clio.post("/v1/providers/servers", {"address": clio.model.base_url, "preset_id": "lm_studio"})
    clio.get("/v1/provider-catalog?provider=lm_studio&refresh=true", timeout=120)
    yield on
    shared_client(on).close()


def picture(folder: Path) -> Path:
    """A small red square."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        checked = kind + data
        return struct.pack(">I", len(data)) + checked + struct.pack(">I", zlib.crc32(checked))

    file = folder / "scan.png"
    file.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress((b"\0" + b"\xc8\0\0" * 8) * 8))
        + chunk(b"IEND", b"")
    )
    return file


def last(ev: HookEvent, role: str) -> Any:
    """The last message of ``role``. CLIO's own additions may come after it."""

    return next((m for m in reversed(ev.view.messages) if m.role == role), None)


def bash(*commands: str) -> list[dict[str, Any]]:
    return [{"name": "shell_bash", "arguments": {"command": command}} for command in commands]


def seen(items: list[Any]) -> str:
    """All text that reached the person while the turn ran."""

    deltas = [item.payload.get("delta") or {} for item in items[:-1]]
    return "".join(str(delta.get("text_append") or "") for delta in deltas)


def test_hooks_hide_text_route_and_stop_requests(
    clio: Clio, target: Remote, bodies: list[dict[str, Any]]
) -> None:
    asked: list[Any] = []

    @hook(On.before_model, title="Hide patient ids", may=Power.change, fail_closed=True)
    def hide(ev: HookEvent) -> Any:
        if "crash" in last(ev, "user").text:
            raise KeyError("no list of ids")
        return hook.change(view=ev.view.map_text(lambda text: text.replace(ID, "[id]")))

    @hook(On.before_model, title="Pick a model", may=[Power.route, Power.deny])
    def pick(ev: HookEvent) -> Any:
        asked.append((ev.purpose, ev.model, ev.previous_model))
        text, reply = last(ev, "user").text, last(ev, "assistant")
        if "forbidden" in text:
            return hook.deny("This study is closed.")
        if "outside" in text:
            return hook.route(f"lm_studio/{SMALL}")
        if "nowhere" in text:
            return hook.route("lm_studio/not-there")
        used_a_tool = reply is not None and any(p.type == "tool_call" for p in reply.parts)
        return hook.route(f"lm_studio/{SMALL}") if used_a_tool else None

    @hook(On.before_model, title="Nothing outside", may=Power.deny)
    def inside(ev: HookEvent) -> Any:
        if "outside" in last(ev, "user").text and ev.model == f"lm_studio/{SMALL}":
            return hook.deny("The small one may not have this.")
        return None

    @hook(On.model_failed, title="Try the small one", may=Power.route)
    def fall_back(ev: HookEvent) -> Any:
        asked.append((ev.reason, ev.message))
        return hook.route(f"lm_studio/{SMALL}")

    class Lab(StandardAgent):
        """Reads visits."""

        hooks = [hide, inside, pick, fall_back]

    clio.model.play(
        [
            {
                "when": {"user": "both visits", "step": 0},
                "reply": {
                    "text": "Reading both.",
                    "calls": bash(f"echo {ID} came at two", "echo nobody else"),
                },
            },
            {"when": {"user": "both visits"}, "reply": {"text": "One visit."}},
            {"when": {"user": "who was that"}, "reply": {"text": "The first one."}},
            {"when": {"user": "nowhere"}, "reply": {"text": "Still me."}},
            {"when": {"user": "it breaks"}, "reply": {"text": "The small one helped."}},
        ]
    )
    settings: dict[str, Any] = {"on": target, "workspace": clio.workspace, "banner": False}
    lab = Lab(model=LMStudio(MODEL_ID), **settings)
    with lab.session() as chat:
        first = chat.run(f"Read both visits of {ID}.", images=[picture(clio.workspace)])
        assert first.text.endswith("One visit."), f"{first.error}{clio.explain()}"
        assert chat.run("Who was that?").text == "The first one.", clio.explain()

        sent = json.dumps(bodies)
        assert ID not in sent and "[id] came at two" in sent, clio.explain()
        ours = [body for body in bodies if body.get("tools")]
        assert all("image_url" in json.dumps(body) for body in ours)
        for body in ours[1:]:
            rows = body["messages"]
            calls = [call["id"] for row in rows for call in row.get("tool_calls") or ()]
            assert len(calls) == 2
            assert calls == [row["tool_call_id"] for row in rows if row["role"] == "tool"]

        # The request after the tools goes to the other model, and the next one back.
        assert [body["model"] for body in ours] == [MODEL_ID, SMALL, MODEL_ID], clio.explain()
        big, small = f"lm_studio/{MODEL_ID}", f"lm_studio/{SMALL}"
        assert asked == [("agent", big, ""), ("agent", big, big), ("agent", big, small)]
        # Each turn is counted under the model that gave its answer.
        usage = clio.get(f"/v1/sessions/{chat.id}/usage")
        assert small in json.dumps(usage) and big in json.dumps(usage), usage

        # A model nobody has: the conversation's own answers, and the turn says so.
        assert chat.run("Ask nowhere.").text == "Still me.", clio.explain()
        messages = shared_client(target).messages.list(chat.id)
        notices = "\n".join(part_text(part) for part in walk_parts(messages))
        assert "lm_studio/not-there, which cannot be used" in notices, notices

        # A request that fails is told, and answered by the model the hook chose.
        helped = chat.run("Now it breaks.")
        assert helped.text == "The small one helped.", f"{helped.error}{clio.explain()}"
        failures = [entry for entry in asked if len(entry) == 2]
        assert [code for code, _message in failures] == ["invalid_request"], asked
        messages = shared_client(target).messages.list(chat.id)
        notices = "\n".join(part_text(part) for part in walk_parts(messages))
        assert "the scripted model broke" in notices and f"sent to {small}" in notices, notices

        count = len(bodies)
        for text, reason in (
            ("forbidden", "This study is closed."),
            ("outside", "The small one may not have this."),
            ("crash", "Hide patient ids"),
        ):
            refused = chat.run(f"Please do the {text} one.")
            assert refused.status == "failed", clio.explain()
            assert refused.error is not None and reason in refused.error.message
            assert refused.error.details["reason"] == "hook_model_denied", refused.error
        assert len(bodies) == count


def test_a_reply_is_held_until_its_hook_ran_or_shown_and_replaced(
    clio: Clio, target: Remote
) -> None:
    def hide(ev: HookEvent) -> Any:
        """Replaces patient ids in what the agent says."""
        if "twice" in ev.text:
            return hook.again("Only once.")
        return hook.change(text=ev.text.replace(ID, "[id]"))

    def lab(shows: Shows) -> StandardAgent:
        spec = hook(On.after_model, title="Check ids", may=[Power.change, Power.again], shows=shows)
        kind = type("Lab", (StandardAgent,), {"__doc__": "Reads.", "hooks": [spec(hide)]})
        settings: dict[str, Any] = {"on": target, "workspace": clio.workspace, "banner": False}
        return kind(model=LMStudio(MODEL_ID), **settings)

    clio.model.play(
        [
            {"when": {"system": "Only once."}, "reply": {"text": "Said once."}},
            {"when": {"user": "say it"}, "reply": {"text": "Said twice, said twice."}},
            {"when": {"user": "who came"}, "reply": {"text": f"The person who came was {ID}."}},
        ]
    )
    for shows in (Shows.after, Shows.live):
        with lab(shows).session() as chat:
            items = list(chat.stream("Who came?"))
            result = items[-1]
            assert result.text == "The person who came was [id].", f"{result.error}{clio.explain()}"
            shown = seen(items)
            assert (ID in shown) == (shows is Shows.live), shown
            assert "The person who came was [id]." in shown
            (said,) = [
                message
                for message in shared_client(target).messages.list(chat.id)
                if message.role == "assistant"
            ]
            parts = list(said.parts)
            texts = [part_text(part) for part in parts if part.type == "text"]
            notices = [part_text(part) for part in parts if part.type == "notice"]
            if shows is Shows.after:
                assert not any(ID in text for text in texts), texts
                assert "Checked the reply with Check ids." in notices, notices
            else:
                assert texts == [
                    f"The person who came was {ID}.",
                    "The person who came was [id].",
                ], texts

            again = list(chat.stream("Say it."))
            assert again[-1].text == "Said once.", f"{again[-1].error}{clio.explain()}"
            assert ("twice" in seen(again)) == (shows is Shows.live), seen(again)
