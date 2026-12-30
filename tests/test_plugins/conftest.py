"""What the tests of plugins share."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from clio_agent.runtime import own_downloads
from tests.test_plugins.test_plugin_environments import Index


@pytest.fixture
def index(monkeypatch: pytest.MonkeyPatch) -> Iterator[Index]:
    """A package index on this computer, which ``uv`` asks in place of PyPI."""

    served = Index()
    monkeypatch.setenv("UV_DEFAULT_INDEX", served.url)
    monkeypatch.setenv("UV_HTTP_RETRIES", "0")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield served
    served.open.set()
    served.server.shutdown()
    served.server.server_close()


@pytest.fixture(autouse=True)
def _downloads_may_start() -> None:
    """A server another test stopped in this process does not keep ``uv`` from starting."""

    own_downloads.allow()
