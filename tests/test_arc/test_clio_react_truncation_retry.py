"""A step whose reply spent the whole output budget reasoning is sent again.

Reasoning models (Ergo on the ALCF gateway) sometimes think through the entire
``max_tokens`` and stop with ``finish_reason=length``, no text and no call. Nothing
ran, so the loop asks again, up to ``lm_retries()`` times. A truncated reply that
carries answer text or a call still fails the turn at once.
"""

from __future__ import annotations

from typing import Any

import dspy
import pytest

from clio_agent.gact.agents.clio_react import ClioReAct
from clio_agent.lm.policy import LMOutputTruncatedError
from tests._scripted_engine import Reply, ScriptedEngine, calls, scripted_lm

from .conftest import live_plane_context

SESSION, SCOPE = "s1", "agentA"
ALL_REASONING = Reply(thinking="still thinking " * 20, finish_reason="length")
SUBMIT = calls(("submit", {"answer": "FINAL"}), text="done")


def _search(q: str) -> str:
    """A deterministic search tool."""
    return "R"


def _run(arc: Any, script: list[Reply]) -> tuple[Any, ScriptedEngine]:
    agent = ClioReAct("question -> answer", tools=[dspy.Tool(_search, name="search")])
    lm, engine = scripted_lm(script)
    with live_plane_context(arc, session=SESSION, scope=SCOPE):
        with dspy.context(lm=lm):
            return agent(question="find alpha"), engine


@pytest.fixture(autouse=True)
def _two_retries(monkeypatch):
    monkeypatch.setenv("CLIO_LM_TRANSIENT_RETRIES", "2")


def test_reasoning_only_truncation_is_sent_again(arc):
    pred, engine = _run(arc, [ALL_REASONING, SUBMIT])

    assert (pred.answer, pred.termination_reason) == ("FINAL", "submit")
    assert len(engine.requests) == 2
    # The same step again: the discarded attempt adds nothing to the wire.
    assert engine.requests[1].messages == engine.requests[0].messages


def test_retries_are_bounded(arc):
    with pytest.raises(LMOutputTruncatedError):
        _run(arc, [ALL_REASONING, ALL_REASONING, ALL_REASONING, SUBMIT])


def test_no_retry_when_the_operator_disables_retries(arc, monkeypatch):
    monkeypatch.setenv("CLIO_LM_TRANSIENT_RETRIES", "0")
    with pytest.raises(LMOutputTruncatedError):
        _run(arc, [ALL_REASONING, SUBMIT])


@pytest.mark.parametrize(
    "cut_off",
    [
        Reply(text="The answer is", finish_reason="length"),
        Reply(thinking="plan", calls=(("search", {"q": "alpha"}),), finish_reason="length"),
    ],
    ids=["visible-text", "tool-call"],
)
def test_truncation_with_text_or_a_call_still_fails_at_once(arc, cut_off):
    with pytest.raises(LMOutputTruncatedError):
        _run(arc, [cut_off, SUBMIT])


def test_a_notice_that_cannot_be_shown_does_not_fail_the_retry(arc, monkeypatch):
    # The emitter loop can still be busy with the discarded reply's reasoning
    # deltas, so after_live_chunks times out; the retry must go on regardless.
    def busy(*_args: Any, **_kwargs: Any) -> bool:
        raise TimeoutError

    monkeypatch.setattr("clio_agent.gact.model_notices.post_model_notice", busy)
    pred, engine = _run(arc, [ALL_REASONING, SUBMIT])

    assert (pred.answer, pred.termination_reason) == ("FINAL", "submit")
    assert len(engine.requests) == 2
