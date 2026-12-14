from __future__ import annotations

from types import SimpleNamespace

import clio_agent.gact.agents.resolution as session_resolution
from clio_agent.gact import message_submission


class _FakeService:
    def __init__(
        self,
        *,
        background_sync_active: bool = True,
        ready_error: object | None = None,
        bootstrap_standard: bool = True,
    ) -> None:
        self._background_sync_active = background_sync_active
        self.ready_error = ready_error
        self._bootstrap_standard = bootstrap_standard

    def is_bootstrap_standard(self, _resolution: object) -> bool:
        return self._bootstrap_standard


def _app(messages: list[object]) -> SimpleNamespace:
    return SimpleNamespace(state=SimpleNamespace(messages={"sid": messages}))


def test_bootstrap_sync_pending_for_first_message(monkeypatch) -> None:
    service = _FakeService()
    monkeypatch.setattr(session_resolution, "plugin_service", lambda _app: service)
    monkeypatch.setattr(session_resolution, "session_resolution", lambda _app, _sid: object())

    assert message_submission._bootstrap_sync_in_progress(_app([]), "sid")


def test_bootstrap_sync_not_pending_after_first_message(monkeypatch) -> None:
    service = _FakeService()
    monkeypatch.setattr(session_resolution, "plugin_service", lambda _app: service)
    monkeypatch.setattr(session_resolution, "session_resolution", lambda _app, _sid: object())

    assert not message_submission._bootstrap_sync_in_progress(_app([object()]), "sid")


def test_bootstrap_sync_not_pending_after_sync_error(monkeypatch) -> None:
    service = _FakeService(ready_error=RuntimeError("sync failed"))
    monkeypatch.setattr(session_resolution, "plugin_service", lambda _app: service)
    monkeypatch.setattr(session_resolution, "session_resolution", lambda _app, _sid: object())

    assert not message_submission._bootstrap_sync_in_progress(_app([]), "sid")
