"""The SSE reconnect budget counts drops in a row: a drop after new events refills it."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from clio_agent.client.errors import ClioConnectionError
from clio_agent.client.events import EventStream


def _stream(segments: list[list[int]]) -> EventStream:
    """Each segment yields events with these ids, then the connection times out."""

    stream = EventStream(None, "sess_1", reconnect_attempts=1, reconnect_wait_s=0.0)  # type: ignore[arg-type]
    pending = list(segments)

    def consume_once() -> Any:
        ids = pending.pop(0) if pending else []
        for event_id in ids:
            stream.last_event_id = max(stream.last_event_id, event_id)
            yield event_id
        raise httpx.ReadTimeout("quiet")

    stream._consume_once = consume_once  # type: ignore[method-assign]
    return stream


def test_drops_after_progress_do_not_use_up_the_budget() -> None:
    stream = _stream([[1, 2], [3], [4, 5], [6]])
    seen: list[int] = []
    with pytest.raises(ClioConnectionError):
        for event in stream:
            seen.append(event)
    # Four drops, each after new events, with a budget of one: all six arrive; the
    # stream gives up only after two drops in a row that brought nothing.
    assert seen == [1, 2, 3, 4, 5, 6]


def test_drops_without_progress_exhaust_the_budget() -> None:
    stream = _stream([[1], [], []])
    seen: list[int] = []
    with pytest.raises(ClioConnectionError, match="last_event_id=1"):
        for event in stream:
            seen.append(event)
    assert seen == [1]
