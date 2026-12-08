"""Claude Code as a DSPy 3.4 engine (:mod:`clio_agent.providers.claude_code_engine`).

Pins, against a fake pooled SDK client (no CLI, no network):

* the request crosses as text plus native image/document blocks; the system prompt and
  tool rules ride the SDK's ``system_prompt``; the reply's tool block comes back typed;
* one SDK session per conversation inside an agent loop: append-only calls send only
  the new messages under the same session id; an edit or a failure resets typed;
* streaming: thinking, visible text (the block held back), usage with cache reads and
  writes; ``max_tokens`` is a ``length`` finish;
* a refused sign-in / an exhausted plan raise clio's typed errors; a timeout and a
  dead transport raise ``dspy.lm15`` types; an empty reply is a server error.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import dspy
import pytest
from dspy.lm15 import (
    DocumentPart,
    FunctionTool,
    ImagePart,
    Message,
    Request,
    ServerError,
    TextPart,
    ToolCallPart,
    ToolResultPart,
)
from dspy.lm15 import TimeoutError as LMTimeoutError

from clio_agent.gact import context as gact_context
from clio_agent.gact.agents.clio_react import ClioReAct
from clio_agent.lm.engines.text_tools import FENCE, INVALID_TOOL_CALL, TURN_REMINDER
from clio_agent.providers import claude_code_conversation, claude_code_engine, stateful_common
from clio_agent.providers.claude_code_engine import AsyncClaudeCodeEngine, ClaudeCodeEngine
from clio_agent.providers.claude_code_errors import ClaudeCodeSignedOutError
from clio_agent.providers.claude_code_plan_limit import ClaudeCodePlanLimitError

MODEL = "claude-sonnet-4-6"
SEARCH = FunctionTool(
    name="search",
    description="Search.",
    parameters={"type": "object", "properties": {"q": {"type": "string"}}},
)


# The engine dispatches on the SDK message class names (duck-typed, no SDK import).
@pytest.fixture(autouse=True)
def _json_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests cover the fenced JSON call protocol (``lm.text_tool_protocol: json``);
    the invoke protocol, the default, has its own (``tests/test_lm/test_invoke_calls.py``)."""
    monkeypatch.setenv("CLIO_TEXT_TOOL_PROTOCOL", "json")


class StreamEvent:
    def __init__(self, event: dict[str, Any]) -> None:
        self.event = event


class TextBlock:
    def __init__(self, text: str) -> None:
        self.text = text


class AssistantMessage:
    def __init__(self, text: str, error: str | None = None) -> None:
        self.content = [TextBlock(text)] if text else []
        self.error = error
        self.usage = None
        self.stop_reason = None


class ResultMessage:
    def __init__(self, **kw: Any) -> None:
        self.usage = kw.get("usage")
        self.stop_reason = kw.get("stop_reason")
        self.result = kw.get("result")
        self.is_error = kw.get("is_error", False)
        self.api_error_status = kw.get("api_error_status")
        self.subtype = kw.get("subtype")
        self.model_usage = None
        self.total_cost_usd: float | None = None


class SystemMessage:
    def __init__(self, subtype: str, data: dict[str, Any]) -> None:
        self.subtype = subtype
        self.data = data


class RateLimitEvent:
    def __init__(self, status: str) -> None:
        self.rate_limit_info = SimpleNamespace(
            status=status, rate_limit_type="five_hour", resets_at=None
        )


def _text(text: str) -> StreamEvent:
    return StreamEvent(
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}}
    )


def _thinking(text: str) -> StreamEvent:
    return StreamEvent(
        {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": text}}
    )


def _result(**kw: Any) -> ResultMessage:
    kw.setdefault(
        "usage",
        {
            "input_tokens": 20,
            "output_tokens": 4,
            "cache_read_input_tokens": 300,
            "cache_creation_input_tokens": 12,
        },
    )
    return ResultMessage(**kw)


class FakeEntry:
    """A pooled client: like the real entry, it holds the conversation it was sent."""

    def __init__(self, pool: FakePool) -> None:
        self.pool = pool
        self.stderr_ring = SimpleNamespace(tail=lambda: "")
        self.conversation: Any = None
        self.pending_reset: str | None = None

    def forget_conversation(self) -> None:
        from clio_agent.providers.claude_code_sessions import _StreamClientEntry

        _StreamClientEntry.forget_conversation(self)  # type: ignore[arg-type]

    async def stream(self, **kwargs: Any) -> Any:
        self.pool.sends.append(kwargs)
        turn = self.pool.turns.pop(0)
        if isinstance(turn, BaseException):
            raise turn
        for message in turn:
            yield message


class FakePool:
    def __init__(self) -> None:
        self.turns: list[list[Any] | BaseException] = []
        self.sends: list[dict[str, Any]] = []
        self.entries: dict[str, FakeEntry] = {}

    def entry_for(self, *, session_id: str, **_kw: Any) -> FakeEntry:
        return self.entries.setdefault(session_id, FakeEntry(self))

    def bump_construct(self) -> None:
        return None


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakePool]:
    fake = FakePool()
    monkeypatch.setattr(claude_code_engine, "_STREAM_CLIENT_POOL", fake)
    # No SDK import/install in a unit test: the pool is faked.
    monkeypatch.setattr(claude_code_engine, "require_claude_agent_sdk", lambda: None)
    claude_code_conversation.forward_resets().clear_for_tests()
    claude_code_engine._SESSION_COST.clear()
    yield fake
    claude_code_conversation.forward_resets().clear_for_tests()
    claude_code_engine._SESSION_COST.clear()


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    from clio_agent.runtime import stream_audit

    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(stream_audit, "stream_audit_enabled", lambda: True)
    monkeypatch.setattr(
        stream_audit, "stream_audit", lambda stage, **row: rows.append({"stage": stage, **row})
    )
    return rows


@pytest.fixture
def loop_scope() -> Iterator[None]:
    session_token = gact_context.set_session_id("sess-a")
    scope_token = gact_context.set_react_scope("main", "react")
    try:
        with stateful_common.stateful_scope():
            yield
    finally:
        gact_context.reset(scope_token)
        gact_context.reset(session_token)


HEAD = Message.user("what?")


def _request(*messages: Message, system: str = "You are clio.") -> Request:
    return Request(model=f"claude_code/{MODEL}", system=system, messages=messages, tools=(SEARCH,))


def _step(i: int) -> tuple[Message, Message]:
    call = ToolCallPart(id=f"c{i}", name="search", input={"q": str(i)})
    return (
        Message.assistant([TextPart(text=f"step {i}"), call]),
        Message(
            role="tool",
            parts=(ToolResultPart(id=f"c{i}", name="search", content=(TextPart(text=f"r{i}"),)),),
        ),
    )


def _run(request: Request, engine: AsyncClaudeCodeEngine | None = None) -> Any:
    return asyncio.run((engine or AsyncClaudeCodeEngine(MODEL)).complete(request))


def _stateful(rows: list[dict[str, Any]]) -> list[tuple[str, str | None]]:
    return [
        (r["stateful_mode"], r.get("reason")) for r in rows if r["stage"] == "provider.stateful"
    ]


def test_the_request_crosses_as_text_with_the_system_on_the_sdk_option(pool: FakePool) -> None:
    block = f'\n{FENCE}\n[{{"name": "search", "arguments": {{"q": "x"}}}}]\n```'
    pool.turns = [[_thinking("plan"), _text("Looking." + block), _result()]]
    response = _run(_request(HEAD))

    [send] = pool.sends
    # Stable tool text first, the system prompt (ending in per-session facts) last.
    assert send["system_prompt"].startswith("# How you act")
    assert send["system_prompt"].endswith("You are clio.")
    assert send["payload"] == f"[user]\nwhat?\n\n{TURN_REMINDER}"
    assert send["native_blocks"] == []
    parts = response.message.parts
    assert parts[0].text == "plan"
    assert parts[1] == TextPart(text="Looking.")
    assert (parts[2].name, parts[2].input) == ("search", {"q": "x"})
    usage = response.usage
    # lm15's convention: input is the whole prompt, the cache counts are parts of it.
    assert (usage.input_tokens, usage.cache_read_tokens, usage.cache_write_tokens) == (
        20 + 300 + 12,
        300,
        12,
    )


def test_images_and_documents_ride_as_native_blocks(pool: FakePool) -> None:
    pool.turns = [[_text("seen"), _result()]]
    image = ImagePart(data="aGk=", media_type="image/png")
    pdf = DocumentPart(data="JVBE", media_type="application/pdf")
    _run(_request(Message(role="user", parts=(TextPart(text="look"), image, pdf))))
    assert pool.sends[0]["native_blocks"] == [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "aGk="}},
        {
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": "JVBE"},
        },
    ]


def test_missing_opening_fence_is_a_protocol_error_not_a_completed_answer(pool: FakePool) -> None:
    """The live Sonnet child emitted call JSON plus only its closing fence."""
    raw = '[{"name":"search","arguments":{"q":"actual data"}}]\n```'
    pool.turns = [[_text(raw), _result()]]

    response = _run(_request(HEAD))

    [call] = [part for part in response.message.parts if isinstance(part, ToolCallPart)]
    assert call.name == INVALID_TOOL_CALL
    assert isinstance(call.input["error"], str)
    assert "opening" in call.input["error"]
    assert call.input["block"] == raw
    assert response.finish_reason == "tool_call"
    assert not any(
        isinstance(part, ToolCallPart) and part.name == "search" for part in response.message.parts
    )


def test_xml_invoke_is_a_protocol_error_not_a_completed_answer(pool: FakePool) -> None:
    """The live Haiku parent emitted native XML instead of the advertised call format."""
    raw = '<invoke name="search">\n<parameter name="q">actual data</parameter>\n</invoke>'
    pool.turns = [[_text(raw), _result()]]

    response = _run(_request(HEAD))

    [call] = [part for part in response.message.parts if isinstance(part, ToolCallPart)]
    assert call.name == INVALID_TOOL_CALL
    assert isinstance(call.input["error"], str) and "XML" in call.input["error"]
    assert call.input["block"] == raw
    assert response.finish_reason == "tool_call"


def test_xml_parameter_fragment_is_a_protocol_error_not_a_completed_answer(pool: FakePool) -> None:
    """Haiku's live post-Stop read lost its invoke opener and silently ended the turn."""
    raw = '<parameter name="q">actual data</parameter>\n</invoke>\n</invoke>'
    pool.turns = [[_text(raw), _result()]]

    response = _run(_request(HEAD))

    [call] = [part for part in response.message.parts if isinstance(part, ToolCallPart)]
    assert call.name == INVALID_TOOL_CALL
    assert isinstance(call.input["error"], str) and "XML" in call.input["error"]
    assert call.input["block"] == raw
    assert response.finish_reason == "tool_call"


@pytest.mark.usefixtures("clio_core_plane")
@pytest.mark.parametrize(
    ("malformed", "error"),
    [
        ('[{"name":"search","arguments":{"q":"actual data"}}]\n```', "missing opening"),
        ('<invoke name="search"><parameter name="q">actual data</parameter></invoke>', "XML"),
        ('<parameter name="q">actual data</parameter>\n</invoke>\n</invoke>', "XML"),
        pytest.param("<br>\n" * 2000, "only line breaks or one word", id="formatting-only"),
        pytest.param(
            '{"tool_calls":[{"name":"search","arguments":{"q":"actual data"}}]}',
            "fenced",
            id="bare-envelope",
        ),
        pytest.param(
            '{"name":"search","arguments":{"q":"actual data"}}',
            "fenced",
            id="bare-call-object",
        ),
        pytest.param(
            '{"name":"search","arguments":{"q":"actual data"}}\n```',
            "missing opening",
            id="orphaned-call-object",
        ),
        pytest.param(
            '<tool_calls>[{"name":"search","arguments":{"q":"actual data"}}]</tool_calls>',
            "XML",
            id="xml-container",
        ),
        pytest.param(
            '<parameter name="tool_calls">'
            '[{"name":"search","arguments":{"q":"actual data"}}]</parameter>',
            "XML",
            id="xml-parameter-container",
        ),
    ],
)
def test_loop_recovers_malformed_call_before_running_the_corrected_call(
    pool: FakePool, malformed: str, error: str
) -> None:
    """A malformed call cannot complete the child or execute before correction."""
    executed: list[str] = []

    def search(q: str) -> str:
        """Record actual execution and return its observed output."""
        executed.append(q)
        return "ACTUAL_SEARCH_OUTPUT"

    raw = '[{"name":"search","arguments":{"q":"actual data"}}]\n```'
    pool.turns = [
        [_text(malformed), _result()],
        [_text(f"{FENCE}\n{raw}"), _result()],
        [_text("ACTUAL_SEARCH_OUTPUT"), _result()],
    ]
    lm = dspy.LM(
        f"claude_code/{MODEL}",
        engine=ClaudeCodeEngine(MODEL),
        async_engine=AsyncClaudeCodeEngine(MODEL),
        cache=False,
        num_retries=0,
    )
    agent = ClioReAct("question -> answer", tools=[dspy.Tool(search)], max_iters=4)
    with dspy.context(lm=lm):
        result = agent(question="Search for the actual data and report its output")

    assert result.answer == "ACTUAL_SEARCH_OUTPUT"
    assert executed == ["actual data"]
    assert len(pool.sends) == 3
    assert error in pool.sends[1]["payload"]
    assert "(error)" in pool.sends[1]["payload"]
    assert "ACTUAL_SEARCH_OUTPUT" in pool.sends[2]["payload"]


def test_append_only_calls_continue_the_session_with_new_messages_only(
    pool: FakePool, audit: list[dict[str, Any]], loop_scope: None
) -> None:
    pool.turns = [[_text("a"), _result()], [_text("b"), _result()]]
    _run(_request(HEAD))
    _run(_request(HEAD, *_step(0)))

    first, second = pool.sends
    assert second["session_id"] == first["session_id"]
    assert second["payload"] == f"[tool results]\n[c0 search]\nr0\n\n{TURN_REMINDER}"
    assert _stateful(audit) == [("full", "first_call"), ("delta", None)]


def test_an_edited_history_opens_a_new_session(
    pool: FakePool, audit: list[dict[str, Any]], loop_scope: None
) -> None:
    pool.turns = [[_text("a"), _result()], [_text("b"), _result()]]
    _run(_request(HEAD))
    _run(_request(Message.user("another head"), *_step(0)))
    first, second = pool.sends
    assert second["session_id"] != first["session_id"]
    assert _stateful(audit)[-1] == ("full", "prefix_mismatch")


def test_a_failed_query_resets_the_session(
    pool: FakePool, audit: list[dict[str, Any]], loop_scope: None
) -> None:
    pool.turns = [[_text("a"), _result()], TimeoutError(), [_text("b"), _result()]]
    _run(_request(HEAD))
    with pytest.raises(LMTimeoutError):
        _run(_request(HEAD, *_step(0)))
    _run(_request(HEAD, *_step(0)))
    assert _stateful(audit)[-1] == ("full", "provider_error")


def test_max_tokens_is_a_length_finish(pool: FakePool) -> None:
    pool.turns = [[_text("The answer is"), _result(stop_reason="max_tokens")]]
    assert _run(_request(HEAD)).finish_reason == "length"


def test_a_refused_sign_in_is_the_typed_signed_out_error(pool: FakePool) -> None:
    pool.turns = [
        [
            AssistantMessage("", error="authentication_failed"),
            _result(is_error=True, api_error_status=401, result="Invalid API key"),
        ]
    ]
    with pytest.raises(ClaudeCodeSignedOutError):
        _run(_request(HEAD))


def test_an_exhausted_plan_is_the_typed_plan_limit_error(pool: FakePool) -> None:
    pool.turns = [[RateLimitEvent("rejected")]]
    with pytest.raises(ClaudeCodePlanLimitError):
        _run(_request(HEAD))


def test_a_blank_reply_is_a_server_error(pool: FakePool) -> None:
    pool.turns = [[_result()]]
    with pytest.raises(ServerError, match="empty content"):
        _run(_request(HEAD))


def test_a_dropped_client_evicts_that_sessions_conversations(
    pool: FakePool, audit: list[dict[str, Any]], loop_scope: None
) -> None:
    """A dropped client takes its conversation with it: the next call is a typed full
    resend. SABOTAGE: make ``forget_conversation`` keep the conversation -> a delta."""
    pool.turns = [[_text("a"), _result()], [_text("b"), _result()]]
    _run(_request(HEAD))
    pool.entries["sess-a"].forget_conversation()
    _run(_request(HEAD, *_step(0)))

    first, second = pool.sends
    assert second["session_id"] != first["session_id"]
    assert second["payload"].startswith("[user]\nwhat?")
    assert _stateful(audit)[-1] == ("full", "session_evicted")


def test_a_dropped_client_of_another_session_leaves_this_one_kept(
    pool: FakePool, audit: list[dict[str, Any]], loop_scope: None
) -> None:
    pool.turns = [[_text("a"), _result()], [_text("b"), _result()]]
    _run(_request(HEAD))
    pool.entry_for(session_id="some-other-session").forget_conversation()
    _run(_request(HEAD, *_step(0)))
    assert _stateful(audit)[-1] == ("delta", None)


def test_the_sdk_cost_reaches_the_turn_usage_as_known(pool: FakePool) -> None:
    import dspy

    from clio_agent.gact.usage import _usage_from_turn_calls
    from clio_agent.providers.claude_code_engine import ClaudeCodeEngine
    from clio_agent.runtime.turn_lm_ledger import route_history
    from tests._turn_ledger import turn_with_calls

    priced = _result()
    priced.total_cost_usd = 0.0125
    pool.turns = [[_text("hi"), priced]]
    lm = dspy.LM(
        f"claude_code/{MODEL}",
        engine=ClaudeCodeEngine(MODEL),
        async_engine=AsyncClaudeCodeEngine(MODEL),
        cache=False,
        num_retries=0,
    )
    route_history(lm)  # as the lm.call callback every clio LM carries does
    with turn_with_calls():
        lm(_request(HEAD))
        usage = _usage_from_turn_calls(0)
    assert (usage["cost_usd"], usage["cost_known"]) == (0.0125, True)


def test_a_kept_sessions_cumulative_cost_is_recorded_per_call(
    pool: FakePool, loop_scope: None
) -> None:
    first, second = _result(), _result()
    first.total_cost_usd, second.total_cost_usd = 0.004, 0.0095  # SDK: session-cumulative
    pool.turns = [[_text("a"), first], [_text("b"), second]]
    one = _run(_request(HEAD))
    two = _run(_request(HEAD, *_step(0)))
    assert pool.sends[1]["session_id"] == pool.sends[0]["session_id"]
    assert one.provider_data == {"cost_usd": 0.004}
    assert two.provider_data == {"cost_usd": pytest.approx(0.0055)}


def test_one_shot_sessions_leave_no_cost_memory(pool: FakePool) -> None:
    priced = _result()
    priced.total_cost_usd = 0.002
    pool.turns = [[_text("a"), priced]]
    assert _run(_request(HEAD)).provider_data == {"cost_usd": 0.002}
    assert claude_code_engine._SESSION_COST == {}


def test_redacted_thinking_is_recorded_typed_not_dropped(
    pool: FakePool, audit: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.providers import claude_code_stream_events

    durable: list[int] = []
    monkeypatch.setattr(
        claude_code_stream_events,
        "stream_audit",
        lambda stage, **row: audit.append({"stage": stage, **row}),
    )
    monkeypatch.setattr(
        claude_code_stream_events,
        "_emit_redacted_thinking_trace_event",
        lambda *, call_index, tokens: durable.append(tokens),
    )
    redacted = StreamEvent(
        {
            "type": "content_block_delta",
            "delta": {"type": "thinking_delta", "thinking": "", "estimated_tokens": 40},
        }
    )
    pool.turns = [[redacted, redacted, _text("ok"), _result()]]
    response = _run(_request(HEAD))

    assert [p.type for p in response.message.parts] == ["text"]  # nothing authored as thinking
    rows = [r for r in audit if r.get("duplicate_reason") == "provider_thinking_redacted"]
    assert [r["thinking_tokens_estimated"] for r in rows] == [40, 40]
    assert durable == [40]  # one durable trace event per call


def test_a_cli_side_compaction_is_refused_typed_and_resets_the_conversation(
    pool: FakePool, audit: list[dict[str, Any]], loop_scope: None
) -> None:
    """The Claude Code CLI compacting its own session changes the model's real context
    behind clio-core: the call is refused as a context limit with the CLI's numbers (the
    loop compacts clio's transcript), and the next call is a full send, reason recorded."""
    from dspy.lm15 import ContextLengthError

    compacted = SystemMessage(
        subtype="compact_boundary",
        data={
            "type": "system",
            "subtype": "compact_boundary",
            "compact_metadata": {"trigger": "auto", "pre_tokens": 181_000},
        },
    )
    pool.turns = [
        [_text("a"), _result()],
        [compacted, _text("b"), _result()],
        [_text("c"), _result()],
    ]
    _run(_request(HEAD))
    with pytest.raises(ContextLengthError, match="pre_tokens=181000"):
        _run(_request(HEAD, *_step(0)))
    _run(_request(HEAD, *_step(0), *_step(1)))

    assert _stateful(audit) == [
        ("full", "first_call"),
        ("delta", None),
        ("full", "provider_truncated"),
    ]
    assert pool.sends[2]["session_id"] != pool.sends[1]["session_id"]
    [dropped] = [r for r in audit if r["stage"] == "provider.history_dropped"]
    assert dropped["trigger"] == "auto"
    assert dropped["pre_tokens"] == 181_000


def test_an_unhandled_sdk_message_is_audited_not_dropped(
    pool: FakePool, audit: list[dict[str, Any]]
) -> None:
    class SomethingNew:
        pass

    pool.turns = [[SomethingNew(), _text("a"), _result()]]
    _run(_request(HEAD))

    [row] = [r for r in audit if r["stage"] == "provider.message_unhandled"]
    assert row["message_type"] == "SomethingNew"


def test_a_released_entry_is_retried_once_on_the_sessions_fresh_entry(pool: FakePool) -> None:
    """A dead pooled entry before anything was sent takes the session's fresh entry once.

    Live, a workflow step failed with "claude agent sdk entry released during a queued
    connect": its entry was released between ``entry_for`` and the connect, and the
    error, typed as retryable, was never retried.
    """
    from clio_agent.providers.claude_code_lifecycle import DEAD_ENTRY_MARKER

    pool.turns = [RuntimeError(DEAD_ENTRY_MARKER), [_text("fine"), _result()]]
    response = _run(_request(HEAD))
    assert [p.text for p in response.message.parts if isinstance(p, TextPart)] == ["fine"]
    assert len(pool.sends) == 2
    # A second release in a row, or any other error, is not retried.
    pool.turns = [RuntimeError(DEAD_ENTRY_MARKER), RuntimeError(DEAD_ENTRY_MARKER)]
    with pytest.raises(Exception, match="released during a queued connect"):
        _run(_request(HEAD))
    pool.turns = [RuntimeError("something else"), [_text("never"), _result()]]
    with pytest.raises(Exception, match="something else"):
        _run(_request(HEAD))
