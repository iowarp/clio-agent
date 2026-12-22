"""Fixtures for the SDK test suite.

The SDK is exercised against the REAL in-process gact app
(``build_app()``) over a genuine httpx transport — no live server, no
mocks of the wire: the client's own in-process transport
(:class:`clio_agent.client.inprocess.StreamingASGITransport`).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from clio_agent.client import ClioClient, ClioOptions
from clio_agent.client.inprocess import StreamingASGITransport
from clio_agent.gact.app import build_app

# --------------------------------------------------------------------------- #
# stub agent — same contract the gact suite drives turns with
# --------------------------------------------------------------------------- #


@dataclass
class StubPrediction:
    answer: str = "stub answer"
    selected_expert: str = "data_expert"
    routing_rationale: str = "stubbed routing"
    permissions_requested: list[dict[str, Any]] = field(default_factory=list)


class StubAgent:
    """Minimal ClioAgent stand-in: records calls, returns a canned turn."""

    def __init__(
        self,
        answer: str = "stub answer",
        permissions_requested: list[dict[str, Any]] | None = None,
    ) -> None:
        self.answer = answer
        self.permissions_requested = list(permissions_requested or [])
        self.calls: list[tuple[str, str]] = []

    def forward(self, question: str, session_id: str) -> StubPrediction:
        self.calls.append((question, session_id))
        return StubPrediction(
            answer=self.answer,
            permissions_requested=self.permissions_requested,
        )


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #


def _fresh_arc(tmp_path: Path) -> Any:
    """Use the private Core writer required by durable product message acceptance."""

    from clio_agent.arc.memory import ARCMemory
    from clio_agent.arc.storage import make_arc_store

    return ARCMemory(data_dir=str(tmp_path / "arc"), store=make_arc_store(backend="cte"))


@pytest.fixture()
def stub_agent() -> StubAgent:
    return StubAgent()


@pytest.fixture()
def app(tmp_path: Path, stub_agent: StubAgent) -> Any:
    return build_app(
        sessions_path=tmp_path / "sessions.json",
        agent=stub_agent,
        arc=_fresh_arc(tmp_path),
    )


@pytest.fixture()
def transport(app: Any) -> Iterator[StreamingASGITransport]:
    t = StreamingASGITransport(app)
    yield t
    t.close()


@pytest.fixture()
def client(transport: StreamingASGITransport) -> Iterator[ClioClient]:
    with ClioClient(ClioOptions(url="http://testserver"), transport=transport) as c:
        yield c
