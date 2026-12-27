"""No setting: the script answers the calls to its own tools and hooks while it holds the
session (:class:`~clio_agent.client.script_host.ScriptHost`)."""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run

SETTINGS: dict[str, str] = {}
_HOST = "script_host"


def on_session(run: Run, given: dict[str, Any]) -> None:
    from clio.script_functions import host  # noqa: PLC0415 - import cycle

    assert run.session is not None
    if (answering := host(run.client, run.session.id, run.agent)) is not None:
        run.state[_HOST] = answering


def on_close(run: Run) -> None:
    if (answering := run.state.pop(_HOST, None)) is not None:
        answering.close()
