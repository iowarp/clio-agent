"""Recovering from a request too long for the model: what the summary reads and keeps."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from dspy.lm15 import ContextLengthError, Message, TextPart, ToolCallPart, ToolResultPart

from clio_agent.gact import compaction_overflow, compaction_trigger
from clio_agent.gact.compaction_policy import keep_policy, overflow_keep_policy
from clio_agent.gact.compaction_stages import fold_to_fit
from clio_agent.gact.turn_unfinished import unfinished_turn_error


def test_a_refused_summary_is_folded_in_parts_and_nothing_is_cut(monkeypatch: Any) -> None:
    monkeypatch.setattr("clio_agent.gact.compaction_stages.stream_audit", lambda *a, **k: None)
    long = "x" * 20_000
    messages = (
        Message(role="user", parts=(TextPart(text="find the data"),)),
        Message(role="assistant", parts=(ToolCallPart(id="c1", name="search", input={}),)),
        Message(
            role="tool",
            parts=(ToolResultPart(id="c1", name="search", content=(TextPart(text=long),)),),
        ),
    )
    accepted: list[str] = []

    def _text(part: Any) -> str:
        if isinstance(part, ToolResultPart):  # the result's text counts toward the request
            return "".join(_text(inner) for inner in part.content)
        return part.text if isinstance(part, TextPart) else ""

    def send(request: tuple[Message, ...]) -> str:
        text = "".join(_text(p) for m in request for p in m.parts)
        if len(text) > 6_000:
            raise ContextLengthError("prompt too long")
        accepted.append(text)
        return f"checkpoint {len(accepted)}"

    summary = fold_to_fit(send, messages, "summarize", window=0)
    assert len(accepted) > 1 and summary == f"checkpoint {len(accepted)}"
    assert "find the data" in accepted[0]
    assert sum(text.count("x") for text in accepted) == len(long)  # every character read
    assert all("checkpoint" in text for text in accepted[1:])  # each part carries the last


def test_overflow_recovery_holds_the_newest_step_whole() -> None:
    assert keep_policy().keep_last_steps >= 1
    with overflow_keep_policy():
        policy = keep_policy()
        assert policy.keep_last_steps == 1 and policy.keep_last_turns == 0
        assert policy.keep_head  # the person's request still comes back
    assert keep_policy().keep_last_steps >= 1


def test_a_delta_too_big_beside_the_summary_is_named_in_the_turn_error() -> None:
    state = SimpleNamespace(
        sid="sess_x", sess=SimpleNamespace(routing_mode="auto"), selected_agent="main"
    )
    state.answer_text = ""
    delta = "The step holds: read_file result, 900,000 characters"
    pred = SimpleNamespace(
        termination_reason="context_window_exceeded",
        provider_error="prompt too long",
        overflow_delta=delta,
    )
    error = unfinished_turn_error(state, pred, False)
    assert error is not None and error.error == "context_window_exceeded"
    assert delta in error.message and "The provider said: prompt too long" in error.message
    assert error.details["overflow_delta"] == delta


def test_without_a_context_store_it_reports_and_does_not_compact(
    monkeypatch: Any,
) -> None:
    reported: list[tuple[str, dict[str, Any]]] = []

    def audit(stage: str, /, **fields: Any) -> None:
        reported.append((stage, fields))

    monkeypatch.setattr(compaction_trigger, "stream_audit", audit)  # its stage reporter
    monkeypatch.setattr(
        "clio_agent.gact.agents.clio_react_record.arc_scope", lambda: (None, "sess_x", "main")
    )
    assert compaction_overflow.compact_after_overflow(object(), object()) is False
    assert reported == [
        (
            compaction_overflow.OVERFLOW_NOT_COMPACTED,
            {"session_id": "sess_x", "reason": "no_context_store"},
        )
    ]


def test_auto_compaction_skips_reach_the_trace(monkeypatch: Any) -> None:
    """A skip is never visible only in the optional stream-audit log."""
    from clio_agent.gact import compaction_audit

    traced: list[tuple[Any, ...]] = []
    monkeypatch.setattr(compaction_audit.trace, "event", lambda *a: traced.append(a))
    monkeypatch.setattr(compaction_audit, "_audit", lambda stage, **f: None)
    compaction_audit.stream_audit("compaction.auto_skipped", reason="no_token_count")
    compaction_audit.stream_audit("compaction.started", session_id="s")
    assert traced == [("COMPACT", "%s %s", "compaction.auto_skipped", "reason=no_token_count")]
