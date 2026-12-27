"""``data``: the sources a run's workspace must have (:mod:`clio.data`)."""

from __future__ import annotations

from typing import Any

from clio.data import DataSource, attach, link
from clio.run_settings import Run
from clio.settings import SettingValue

SETTINGS = {"data": "data the workspace must have (data.folder(...), data.s3(...), ...)"}


def check(name: str, value: Any) -> list[DataSource]:
    if not isinstance(value, list | tuple):
        raise TypeError(f"{name} takes a list of sources such as [data.folder(...)]; got {value!r}")
    for entry in value:
        if not isinstance(entry, DataSource):
            raise TypeError(
                f"{name} takes sources made with clio.data, such as data.folder(...); got {entry!r}"
            )
    return list(value)


def before_session(run: Run, given: dict[str, Any]) -> None:
    run.state["data"] = attach(run.client, run.workspace_id, given.get("data") or [])


def on_session(run: Run, given: dict[str, Any]) -> None:
    if sources := run.state.get("data"):
        assert run.session is not None
        link(run.client, run.session.id, sources)


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    row = settings.get("data")
    if row is None or not row.value:
        return []
    return [("data", ", ".join(str(source) for source in row.value), row.source)]


def show(name: str, value: list[DataSource]) -> list[str]:
    return [str(source) for source in value]
