"""``title``: the session's name in the app."""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run

SETTINGS = {"title": "the session's title"}


def check(name: str, value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} takes text; got {value!r}")
    return " ".join(value.split())[:80]


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    return {"title": given["title"]} if given.get("title") else {}


def server_values(run: Run) -> dict[str, Any]:
    assert run.session is not None
    return {"title": run.session.session.title}
