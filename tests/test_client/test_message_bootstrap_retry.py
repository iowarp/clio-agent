"""A first message refused with agent_bootstrap_syncing is sent again, within a bound."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

import clio_agent.client.client as client_mod
from clio_agent.client.client import MessagesAPI
from clio_agent.client.errors import ServiceUnavailableError
from clio_agent.client.types import ErrorInfo


def _refusal(tag: str = "agent_bootstrap_syncing") -> ServiceUnavailableError:
    return ServiceUnavailableError(
        503, ErrorInfo(error=tag, message="Session tools are still loading", recoverable=True)
    )


class _Fake:
    def __init__(self, refusals: list[ServiceUnavailableError]) -> None:
        self.refusals = refusals
        self.calls = 0

    def _request(self, method: str, path: str, **_: Any) -> httpx.Response:
        self.calls += 1
        if self.refusals:
            raise self.refusals.pop(0)
        return httpx.Response(200, json={"message_id": "msg_1"})


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_mod.time, "sleep", lambda _s: None)


def test_bootstrap_syncing_is_retried_until_accepted() -> None:
    fake = _Fake([_refusal(), _refusal()])
    ack = MessagesAPI(fake).post("sess_1", text="hi")  # type: ignore[arg-type]
    assert ack.message_id == "msg_1" and fake.calls == 3


def test_other_503_is_not_retried() -> None:
    fake = _Fake([_refusal("agent_not_available")])
    with pytest.raises(ServiceUnavailableError):
        MessagesAPI(fake).post("sess_1", text="hi")  # type: ignore[arg-type]
    assert fake.calls == 1


def test_retry_stops_at_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_mod, "BOOTSTRAP_SYNC_WAIT_S", -1.0)
    fake = _Fake([_refusal(), _refusal()])
    with pytest.raises(ServiceUnavailableError):
        MessagesAPI(fake).post("sess_1", text="hi")  # type: ignore[arg-type]
    assert fake.calls == 1
