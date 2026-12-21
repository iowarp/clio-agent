"""One search decision is asked once, for every caller, for as long as it stands."""

from __future__ import annotations

import asyncio

import pytest

from clio_agent.search import broker
from clio_agent.tools.servers.web_limits import SearchLimits


@pytest.fixture
def limits(monkeypatch: pytest.MonkeyPatch) -> SearchLimits:
    fresh = SearchLimits()
    monkeypatch.setattr(broker, "SEARCH_LIMITS", fresh)
    monkeypatch.setattr(broker.settings_store, "approve_source", lambda source: None)
    return fresh


DECISION = broker.approval("keenable")


@pytest.mark.asyncio
async def test_thirty_two_callers_raise_one_question_and_all_get_its_answer(
    limits: SearchLimits,
) -> None:
    asked = 0

    async def caller() -> str:
        nonlocal asked
        try:
            return await broker.gate(DECISION)
        except broker.AskPerson:
            asked += 1
            return "asked"

    tasks = [asyncio.create_task(caller()) for _ in range(32)]
    await asyncio.sleep(0.05)
    assert asked == 1
    assert sum(task.done() for task in tasks) == 1  # the others are held, none went on

    broker.apply_answer(DECISION.topic, broker.APPROVE)
    results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
    assert sorted(set(results)) == [broker.APPROVE, "asked"]
    assert results.count(broker.APPROVE) == 31
    assert await broker.gate(DECISION) == broker.APPROVE  # later callers ask nothing


@pytest.mark.asyncio
async def test_a_waiting_caller_is_not_released_by_time(
    limits: SearchLimits, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(broker.AskPerson):
        await broker.gate(DECISION)
    waiting = asyncio.create_task(broker.gate(DECISION))

    clock = [1_000.0]
    monkeypatch.setattr("clio_agent.tools.servers.web_limits.time.time", lambda: clock[0])
    clock[0] += 7 * 24 * 3600  # a week later, by the clock the old lease read
    await asyncio.sleep(1.2)
    assert not waiting.done()

    broker.apply_answer(DECISION.topic, broker.DECLINE)
    assert await asyncio.wait_for(waiting, timeout=5) == broker.DECLINE


@pytest.mark.asyncio
async def test_closing_the_question_unanswered_makes_one_waiter_ask_again(
    limits: SearchLimits,
) -> None:
    with pytest.raises(broker.AskPerson):
        await broker.gate(DECISION)

    async def follower() -> str:
        try:
            return await broker.gate(DECISION)
        except broker.AskPerson:
            return "asked"

    followers = [asyncio.create_task(follower()) for _ in range(3)]
    await asyncio.sleep(0.05)
    assert not any(task.done() for task in followers)

    assert broker.question_closed(DECISION.message) == DECISION.topic
    await asyncio.sleep(1.2)
    done = [task.result() for task in followers if task.done()]
    assert done == ["asked"]  # one new question; the other two wait on it

    broker.apply_answer(DECISION.topic, broker.APPROVE)
    results = await asyncio.wait_for(asyncio.gather(*followers), timeout=5)
    assert sorted(results) == [broker.APPROVE, broker.APPROVE, "asked"]


def test_closing_another_question_or_an_answered_one_releases_nothing(
    limits: SearchLimits,
) -> None:
    assert broker.question_closed("Which scan should I measure?") == ""
    limits.claim(DECISION.topic, {"message": DECISION.message})
    broker.apply_answer(DECISION.topic, broker.APPROVE)
    assert broker.question_closed(DECISION.message) == ""
    assert limits.answer_of(DECISION.topic) == broker.APPROVE


@pytest.mark.asyncio
async def test_a_cancelled_waiter_leaves_the_question_standing(limits: SearchLimits) -> None:
    with pytest.raises(broker.AskPerson):
        await broker.gate(DECISION)
    waiting = asyncio.create_task(broker.gate(DECISION))
    await asyncio.sleep(0.05)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert limits.claim(DECISION.topic) == ("wait", "")
