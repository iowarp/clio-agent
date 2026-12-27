"""``context``: when the session compacts its conversation (:class:`Context`)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from clio.run_settings import Run

SETTINGS = {"context": "when the conversation is compacted (Context)"}


def check(name: str, value: Any) -> Any:
    from clio_agent.client.control import Context  # noqa: PLC0415 - the client's code

    if not isinstance(value, Context):
        raise TypeError(f"{name} takes Context(auto_compact=..., compact_at=...); got {value!r}")
    return value


def on_session(run: Run, given: dict[str, Any]) -> None:
    context = given.get("context")
    if context is None or (context.auto_compact is None and context.compact_at is None):
        return
    assert run.session is not None
    run.client.sessions.set_context_preferences(run.session.id, **asdict(context))


def server_values(run: Run) -> dict[str, Any]:
    assert run.session is not None
    path = f"/v1/sessions/{run.session.id}/context/preferences"
    row = run.client._request("GET", path).json()
    kept = {"auto_compact": "automatic_compaction", "compact_at": "autocompact_pct"}
    return {"context": {name: row.get(key) for name, key in kept.items()}}


def show(name: str, value: Any) -> Any:
    return asdict(value)
