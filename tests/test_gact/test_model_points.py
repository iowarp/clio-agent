"""Contracts of the hooks around a request to a model, at each client's own request builder.

The models are the ones CLIO makes for a provider, and the request is read where the client
built it: as the body a server on this computer received, or from the builder of a client that
speaks through a program. Nothing leaves this computer.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import dspy
import pytest
from clio_schemas.vault import Bearer
from dspy.lm15 import (
    ContinuationState,
    FunctionTool,
    ImagePart,
    Message,
    Request,
    Response,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
    Usage,
)
from dspy.utils.exceptions import LMProviderError, LMServerError

from clio.hooks import HookSpec, On, Power, Purpose, hook
from clio_agent.config import LMProviderConfig, create_lm
from clio_agent.gact import context
from clio_agent.gact.agents.clio_react_media import request_messages
from clio_agent.gact.agents.clio_react_recovery import recover_stream
from clio_agent.gact.agents.clio_react_stream_call import call_lm
from clio_agent.gact.app import build_app
from clio_agent.hooks import engine
from clio_agent.hooks._hook import Hook
from clio_agent.hooks._reasons import hook_reasons
from clio_agent.lm.diffusion import DIFFUSING_FIELD
from clio_agent.lm.model_points import REPEATS, HookDeniedModelCall, with_points
from clio_agent.providers.codex.errors import CodexPlanLimitError

ID = "P123456"
PIXEL = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5E"
    "rkJggg=="
)
TOOLS = (FunctionTool("read", "Read a file", {"type": "object", "properties": {}}),)
MODELS = {
    "lm_studio": "clio-scripted",
    "anthropic": "claude-sonnet-5-5",
    "codex": "gpt-5.5",
    "claude_code": "sonnet",
    "copilot": "gpt-5.5",
}
#: A provider's proof on a thought of its own model. The others put none.
PROOF = {
    "anthropic": ContinuationState("anthropic", "thinking_signature", {"signature": "c2ln"}),
    "codex": ContinuationState(
        "openai", "reasoning_item", {"id": "rs_1", "encrypted_content": "ZW5j"}
    ),
}


class _Forward:
    def forward(self, question: str, session_id: str) -> None:
        raise AssertionError("no turn runs here")


@pytest.fixture
def hooked(tmp_path: Path) -> Iterator[Callable[..., None]]:
    """A conversation, and what gives it hooks."""

    app = build_app(sessions_path=tmp_path / "sessions.json", agent=_Forward())
    workspace = app.state.workspaces.create(name="points", root_path=str(tmp_path))
    session = app.state.sessions.create(workspace_id=workspace.id).id
    tokens = [context.set_app(app), context.set_session_id(session)]
    was = engine.installed()
    try:
        yield lambda *specs: engine.install(
            engine.Dispatcher([Hook.of(spec, "lab") for spec in specs])
        )
    finally:
        engine.install(was)
        for token in reversed(tokens):
            context.reset(token)


@pytest.fixture
def server() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """A model server on this computer that keeps each body and answers none."""

    bodies: list[dict[str, Any]] = []

    class Keep(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802
            bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            said = json.dumps({"error": {"message": "kept", "type": "invalid_request_error"}})
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(said)))
            self.end_headers()
            self.wfile.write(said.encode())

    http = ThreadingHTTPServer(("127.0.0.1", 0), Keep)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{http.server_address[1]}/v1", bodies
    http.shutdown()
    http.server_close()


@pytest.fixture
def codex(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[list[list[dict[str, Any]]], list[dict[str, Any]]]]:
    """A Codex server on this computer: each request takes the next list of frames."""

    script: list[list[dict[str, Any]]] = []
    asked: list[dict[str, Any]] = []

    class Say(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802
            asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            for frame in script[min(len(asked), len(script)) - 1]:
                self.wfile.write(f"event: {frame['type']}\ndata: {json.dumps(frame)}\n\n".encode())

    http = ThreadingHTTPServer(("127.0.0.1", 0), Say)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        "clio_agent.providers.codex.constants.OPENAI_API_BASE",
        f"http://127.0.0.1:{http.server_address[1]}/v1",
    )
    monkeypatch.setattr(
        "clio_agent.providers.codex.direct_engine._acquire_credential",
        lambda: SimpleNamespace(secret=Bearer(token="k"), upkeep=None),
    )
    monkeypatch.setenv("CLIO_LM_TRANSIENT_RETRIES", "1")
    yield script, asked
    http.shutdown()
    http.server_close()


def model_of(provider: str, address: str = "") -> Any:
    known = {"api_base": address} if provider in ("lm_studio", "anthropic") else {}
    return create_lm(
        LMProviderConfig(provider_id=provider, model=MODELS[provider], api_key="k", **known)
    )


def conversation(provider: str, lm: Any) -> Request:
    """Two calls at once, one of which gives a picture, and thoughts with and without the id."""

    proof = (PROOF[provider],) if provider in PROOF else ()

    def call(number: int, path: str) -> ToolCallPart:
        return ToolCallPart(id=f"call_{number}", name="read", input={"path": path})

    said: list[Message] = [
        Message.user(f"What do the scans of {ID} show?"),
        Message(
            role="assistant",
            parts=(
                ThinkingPart("Two files are enough.", proof),
                ThinkingPart(f"It is about {ID}.", proof),
                TextPart(f"Reading both of {ID}."),
                call(1, f"{ID}.txt"),
                call(2, "scan.png"),
            ),
        ),
        Message(
            role="tool",
            parts=(
                ToolResultPart("call_1", (TextPart(f"{ID} came at two"),), "read"),
                ToolResultPart(
                    "call_2",
                    (TextPart("the scan"), ImagePart(media_type="image/png", data=PIXEL)),
                    "read",
                ),
            ),
        ),
    ]
    placed = request_messages(said, lm, lm._clio_tool_result_media)
    return Request(model=lm.model, system="You read files.", messages=tuple(placed), tools=TOOLS)


def built(provider: str, lm: Any, request: Request) -> dict[str, Any]:
    """The body the provider's own client makes of ``request``."""

    if provider == "codex":
        from clio_agent.providers.codex.sse_wire import CodexSSEWire

        asked = replace(request, model=MODELS[provider])
        return json.loads(CodexSSEWire(api_key="k").build_request(asked).body)
    from clio_agent.providers.claude_code_conversation import plan
    from clio_agent.providers.claude_code_engine import _payload as claude_payload
    from clio_agent.providers.copilot.engine import _payload as copilot_payload

    entry = SimpleNamespace(conversation=None, pending_reset=None)
    send = plan(entry, request, request.system or "", (), kept=False)
    text, media = (
        claude_payload(request, send) if provider == "claude_code" else copilot_payload(send, None)
    )
    return {"text": text, "media": media}


def answer(*parts: Any) -> Response:
    called = any(isinstance(part, ToolCallPart) for part in parts)
    return Response(
        id="r",
        model="m",
        message=Message.assistant(list(parts)),
        finish_reason="tool_call" if called else "stop",
        usage=Usage(),
    )


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[Request]:
    """The requests that reach the model's client; each is answered with the same text."""

    found: list[Request] = []

    def call(_lm: Any, prompt: Any = None, *, messages: Any = None, **_kwargs: Any) -> Any:
        found.append(prompt if prompt is not None else messages)
        return answer(TextPart(f"{ID} is fine")) if hasattr(prompt, "messages") else [f"{ID} ok"]

    monkeypatch.setattr(dspy.LM, "__call__", call)
    return found


@hook(On.before_model, title="Hide ids", may=[Power.change], fail_closed=True)
def hide(ev: Any) -> Any:
    """Replaces patient ids before a message is sent to a model."""

    return hook.change(view=ev.view.map_text(lambda text: text.replace(ID, "[id]")))


@pytest.mark.parametrize("provider", sorted(MODELS))
def test_a_rewritten_request_is_one_each_client_can_send(
    provider: str,
    hooked: Callable[..., None],
    server: tuple[str, list[dict[str, Any]]],
    request: pytest.FixtureRequest,
) -> None:
    hooked(hide)
    address, bodies = server
    lm = with_points(model_of(provider, address))
    given = conversation(provider, lm)
    if provider in ("lm_studio", "anthropic"):
        with pytest.raises(Exception, match="kept"):
            lm(given)
        (body,) = bodies
    else:
        found = request.getfixturevalue("asked")
        lm(given)
        body = built(provider, lm, found[0])

    sent = json.dumps(body)
    assert ID not in sent and "[id] came at two" in sent and "[id].txt" in sent
    assert PIXEL in sent
    if provider == "lm_studio":
        rows = body["messages"]
        calls = [call["id"] for row in rows for call in row.get("tool_calls") or ()]
        assert [row["tool_call_id"] for row in rows if row["role"] == "tool"] == calls
        assert calls == ["call_1", "call_2"]
    elif provider == "anthropic":
        blocks = [block for row in body["messages"] for block in row["content"]]
        thoughts = [block for block in blocks if block["type"] == "thinking"]
        # The changed thought is left out: its proof was of the text it had.
        assert [(t["thinking"], t["signature"]) for t in thoughts] == [
            ("Two files are enough.", "c2ln")
        ]
        uses = [block["id"] for block in blocks if block["type"] == "tool_use"]
        results = [block["tool_use_id"] for block in blocks if block["type"] == "tool_result"]
        assert uses == results == ["call_1", "call_2"]
        assert "It is about" not in sent
    elif provider == "codex":
        kinds = [item.get("type") for item in body["input"]]
        assert kinds.count("reasoning") == 1 and "It is about" not in sent
        uses = [item["call_id"] for item in body["input"] if item.get("type") == "function_call"]
        results = [i["call_id"] for i in body["input"] if i.get("type") == "function_call_output"]
        assert uses == results == ["call_1", "call_2"]


@pytest.mark.parametrize("provider", sorted(MODELS))
def test_a_hook_that_gives_the_view_back_changes_no_byte(
    provider: str, hooked: Callable[..., None], asked: list[Request]
) -> None:
    @hook(On.before_model, may=[Power.change, Power.route])
    def same(ev: Any) -> Any:
        return [hook.change(view=ev.view.map_text(str), params=dict(ev.params))]

    lm = model_of(provider, "http://127.0.0.1:9/v1")
    given = conversation(provider, lm)
    hooked(same)
    with_points(lm)(given)
    assert asked == [given]


def test_leaving_records_out_leaves_no_call_without_its_result(
    hooked: Callable[..., None], asked: list[Request]
) -> None:
    @hook(On.before_model, may=[Power.change])
    def shorten(ev: Any) -> Any:
        first = next(part for m in ev.view.messages for part in m.parts if part.type == "tool_call")
        return hook.change(view=ev.view.drop(first.id).append("user", "Be brief."))

    hooked(shorten)
    lm = with_points(model_of("lm_studio", "http://127.0.0.1:9/v1"))
    lm(conversation("lm_studio", lm))
    parts = [part for message in asked[0].messages for part in message.parts]
    assert [part.id for part in parts if isinstance(part, ToolCallPart)] == ["call_2"]
    assert [part.id for part in parts if isinstance(part, ToolResultPart)] == ["call_2"]
    assert asked[0].messages[-1] == Message.user("Be brief.")


def test_hiding_covers_a_compaction_and_a_module_and_a_crash_sends_nothing(
    hooked: Callable[..., None], asked: list[Any]
) -> None:
    lm = model_of("lm_studio", "http://127.0.0.1:9/v1")
    purposes: list[str] = []

    @hook(On.before_model, may=[Power.route])
    def route_the_agent(ev: Any) -> None:
        purposes.append(ev.purpose)

    hooked(hide, route_the_agent)
    for purpose in (Purpose.agent, Purpose.compaction):
        with_points(lm, purpose)(conversation("lm_studio", lm))
    with_points(lm, Purpose.title)(messages=[{"role": "user", "content": f"Name {ID}"}])
    assert len(asked) == 3 and ID not in repr(asked)
    assert asked[2] == [{"role": "user", "content": "Name [id]"}]
    assert purposes == ["agent"]  # one that changes nothing runs for the agent's own work

    @hook(On.before_model, title="Hide ids", may=[Power.change], fail_closed=True)
    def broken(_ev: Any) -> Any:
        raise KeyError("no list of ids")

    hooked(broken)
    for purpose in (Purpose.agent, Purpose.compaction):
        with pytest.raises(HookDeniedModelCall, match="Hide ids") as refused:
            with_points(lm, purpose)(conversation("lm_studio", lm))
        assert refused.value.details["hook"] == "lab.broken"
    assert len(asked) == 3


def test_a_reply_is_changed_or_asked_for_again_up_to_a_limit(
    hooked: Callable[..., None], asked: list[Request]
) -> None:
    lm = with_points(model_of("lm_studio", "http://127.0.0.1:9/v1"))
    given = Request(model=lm.model, messages=(Message.user("Hi"),))

    @hook(On.after_model, may=[Power.change, Power.again])
    def never(ev: Any) -> Any:
        return [hook.again("Say it shorter"), hook.change(text=ev.text.replace(ID, "[id]"))]

    hooked(never)
    reply = lm(given)
    assert [part.text for part in reply.message.parts] == ["[id] is fine"]
    assert len(asked) == 1 + REPEATS
    assert [message.role for message in asked[1].messages] == ["user", "developer"]
    assert "Say it shorter" in asked[1].messages[-1].parts[0].text
    assert "times" in hook_reasons()[-1]["error"]


def test_a_reply_loses_the_calls_a_hook_drops_and_a_crashed_check_withholds_all(
    hooked: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    said = answer(
        ThinkingPart(f"about {ID}"),
        TextPart("Both."),
        ToolCallPart("a", "read", {}),
        ToolCallPart("b", "read", {}),
    )
    monkeypatch.setattr(dspy.LM, "__call__", lambda *_args, **_kwargs: said)
    lm = with_points(model_of("lm_studio", "http://127.0.0.1:9/v1"))
    given = Request(model=lm.model, messages=(Message.user("Hi"),), tools=TOOLS)

    def reply(spec: HookSpec) -> Response:
        hooked(spec)
        return lm(given)

    kept = reply(
        hook(On.after_model, may=Power.change)(lambda ev: hook.change(calls=[ev.calls[1]]))
    )
    assert [part.id for part in kept.message.parts if isinstance(part, ToolCallPart)] == ["b"]
    assert kept.finish_reason == "tool_call"

    def crash(_ev: Any) -> Any:
        raise RuntimeError("no")

    gone = reply(hook(On.after_model, may=Power.change, fail_closed=True)(crash))
    assert [type(part) for part in gone.message.parts] == [TextPart]
    assert ID not in repr(gone) and gone.message.parts[0].text.startswith("This was withheld")
    assert gone.finish_reason == "stop"


def test_a_hook_reads_what_a_model_that_rewrites_its_text_ended_with(
    hooked: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    canvases = [f"The per5on of {ID} w4s", f"The person of {ID} was", f"The person of {ID} was in."]

    async def acall(_lm: Any, prompt: Any = None, **_kwargs: Any) -> Response:
        for text in canvases:
            await dspy.settings.send_stream.send({"choices": [{"delta": {"content": text}}]})
        return answer(TextPart("".join(canvases)))

    monkeypatch.setattr(dspy.LM, "acall", acall)
    seen: list[str] = []

    @hook(On.after_model, may=Power.change)
    def tidy(ev: Any) -> Any:
        seen.append(ev.text)
        return hook.change(text=ev.text.replace(ID, "[id]"))

    model = model_of("lm_studio", "http://127.0.0.1:9/v1")
    model.kwargs["extra_body"] = {DIFFUSING_FIELD: True}
    lm = with_points(model)
    given = Request(model=lm.model, messages=(Message.user("Hi"),))
    hooked(tidy)
    reply = recover_stream(lm, lambda: given, call_lm, lambda: None)
    assert seen == [canvases[-1]]
    assert reply.message.parts[0].text == "The person of [id] was in."


def test_a_failure_is_asked_about_once_the_recovery_is_over_and_stands_without_a_hook(
    hooked: Callable[..., None],
) -> None:
    lm = with_points(model_of("lm_studio", "http://127.0.0.1:9/v1"))
    given = Request(model=lm.model, messages=(Message.user("Hi"),))
    seen: list[Any] = []
    sent: list[Request] = []

    def call(_lm: Any, request: Request) -> Response:
        sent.append(request)
        if len(sent) < 3:
            raise ConnectionError("the server is down")
        return answer(TextPart("Here."))

    @hook(On.model_failed, may=[Power.again, Power.route])
    def wait(ev: Any) -> Any:
        seen.append((ev.reason, ev.message, ev.attempts, ev.model))
        return hook.again("The server was down")

    hooked(wait)
    assert recover_stream(lm, lambda: given, call, lambda: None).message.parts[0].text == "Here."
    model = "lm_studio/clio-scripted"
    down = "the server is down"
    assert seen == [("ConnectionError", down, 0, model), ("ConnectionError", down, 1, model)]
    assert sent[0] == given and len(sent[2].messages) == 3

    sent.clear()
    hooked(hook(On.model_failed, may=Power.route)(lambda _ev: hook.route("nowhere/none")))
    with pytest.raises(ConnectionError, match="the server is down"):
        recover_stream(lm, lambda: given, call, lambda: None)
    assert hook_reasons()[-1]["reason"] == "hook_route_unavailable"


BEGUN = {"type": "response.created", "response": {"id": "resp_1", "model": "gpt-5.5"}}
THOUGHT = {"type": "response.reasoning_summary_text.delta", "output_index": 0, "delta": "Two."}
WRITTEN = {"type": "response.output_text.delta", "output_index": 1, "delta": "Here."}
DONE = {"type": "response.completed", "response": {"id": "resp_1", "output": [], "usage": {}}}
OVERLOADED = {"code": "server_is_overloaded", "message": "At capacity."}
ERROR = {"type": "error", "error": OVERLOADED}
FAILED = {"type": "response.failed", "response": {"id": "resp_1", "error": OVERLOADED}}


@pytest.mark.parametrize(
    "broken", [[ERROR], [BEGUN, FAILED], [BEGUN, THOUGHT, FAILED], [BEGUN, THOUGHT], [BEGUN]]
)
def test_a_codex_reply_that_breaks_off_is_asked_for_again(
    broken: list[Any], hooked: Callable[..., None], codex: Any
) -> None:
    script, asked = codex
    script += [broken, [BEGUN, THOUGHT, WRITTEN, DONE]]
    lm = model_of("codex")
    given = Request(model=lm.model, messages=(Message.user("Hi"),))
    reply = recover_stream(lm, lambda: given, call_lm, lambda: None)
    assert [p.text for p in reply.message.parts if isinstance(p, TextPart)] == ["Here."]
    assert len(asked) == 2 and asked[0] == asked[1]


@pytest.mark.parametrize(
    ("broken", "tries", "error"),
    [
        ([ERROR], 2, LMServerError),
        ([BEGUN, WRITTEN, FAILED], 1, LMServerError),  # the person has read part of the answer
        ([{**ERROR, "error": {"code": "usage_not_included"}}], 1, LMProviderError),
        ([{**ERROR, "error": {"code": "usage_limit_reached"}}], 1, CodexPlanLimitError),
        ([{**ERROR, "status": 403, "error": {"code": "forbidden"}}], 1, LMProviderError),
    ],
)
def test_a_codex_failure_that_stays_or_is_final_ends_the_call_with_its_reason(
    broken: list[Any], tries: int, error: type, hooked: Callable[..., None], codex: Any
) -> None:
    script, asked = codex
    script.append(broken)
    lm = model_of("codex")
    given = Request(model=lm.model, messages=(Message.user("Hi"),))
    with pytest.raises(error) as failed:
        recover_stream(lm, lambda: given, call_lm, lambda: None)
    assert len(asked) == tries
    if error is LMServerError:
        assert "At capacity." in str(failed.value)
