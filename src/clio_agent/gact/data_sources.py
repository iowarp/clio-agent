"""Rows a plugin gives by address, for the charts and tables of any view.

A component's ``dataUri`` may name an address of a plugin's own (``bench://runs``). The plugin's
tab says which data function gives the rows of its schemes (:class:`clio.Tab`, ``sources``), and
a view asks for them through ``POST /v1/data-sources/table-query``: the request of an artifact's
table query with ``uri`` in place of the file, and the conversation that shows the view. The rows are read each
time, and go through the same filter, grouping, sampling and paging as a file's, so a view shows
what is there now. Nothing is stored.
"""

from __future__ import annotations

import asyncio
import tempfile
import threading
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact.artifacts.table_query_models import TableQueryError, TableQueryRequest

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.plugins.records import PluginRecord

#: What reading the rows may take. Unit: seconds.
READ_SECONDS = 60.0


class DataSourceError(ValueError):
    """Rows that cannot be given: ``code`` is stable, the message says why."""

    def __init__(self, code: str, message: str, status: int = 404) -> None:
        super().__init__(message)
        self.code, self.status = code, status


class DataSourceQuery(TableQueryRequest):
    """A table query over a plugin's rows."""

    uri: str
    #: The conversation that shows the view.
    session_id: str


def scheme_of(uri: str) -> str:
    """The scheme of ``uri`` when it can be a plugin's own, else empty."""

    from clio.views import scheme_problem  # noqa: PLC0415

    scheme, separator, rest = uri.partition("://")
    return scheme if separator and rest and not scheme_problem(scheme) else ""


def conversation_plugins(app: Any, session_id: str) -> list[PluginRecord]:
    """The plugins the conversation has, then those that apply in its workspace: one can be both."""

    from clio_agent.gact.views.catalog import applied_plugins, carried_plugins  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    if session is None:
        raise DataSourceError("session_not_found", f"there is no conversation {session_id}")
    applied = applied_plugins(app, str(session.workspace_id or ""), session_id)
    return [*carried_plugins(app, session_id), *applied]


def plugin_giving(app: Any, session_id: str, scheme: str) -> tuple[PluginRecord, str]:
    """The plugin that gives the rows of ``scheme``, and its data function: one the conversation
    has, else one that applies in the workspace."""

    for record in conversation_plugins(app, session_id):
        for tab in record.tabs:
            if name := tab.sources.get(scheme):
                return record, name
    raise DataSourceError(
        "data_source_unknown",
        f"no plugin here gives the rows of {scheme}://: install or add the plugin that made them",
    )


async def read_data(
    app: Any, session_id: str, record: PluginRecord, name: str, request: dict[str, Any]
) -> Any:
    """What the data function ``name`` of a plugin answers for a conversation, now.

    Raises:
        DataSourceError: It could not.
    """

    from clio.host import HostError  # noqa: PLC0415
    from clio_agent.gact.views.data import plugin_declaration  # noqa: PLC0415
    from clio_agent.plugin_host import HostAccess, host_for  # noqa: PLC0415
    from clio_agent.plugins.declaration import PartKind  # noqa: PLC0415
    from clio_agent.plugins.running import (  # noqa: PLC0415
        PartFailed,
        WorkerUnavailable,
        ready_to_run,
        run_part,
    )

    def prepared() -> Any:
        root = Path(record.root)
        declared = plugin_declaration(root)
        return host_for(
            record.id,
            declared.capabilities,
            session_id,
            app=app,
            access=HostAccess.data,
            call="",
            turn="",
            part=name,
            declaration=declared,
            marketplace=record.marketplace,
            root=root,
            asks=False,
        )

    try:
        host = await asyncio.to_thread(prepared)
        await ready_to_run(host)
        async with asyncio.timeout(READ_SECONDS):
            return await run_part(host, PartKind.data, name, {"request": request})
    except TimeoutError as exc:
        message = f"{record.id} took too long to answer {name}"
        raise DataSourceError("data_source_failed", message, 502) from exc
    except (HostError, PartFailed, WorkerUnavailable, ValueError) as exc:
        raise DataSourceError("data_source_failed", str(exc), 502) from exc


async def read_rows(app: Any, session_id: str, uri: str) -> list[dict[str, Any]]:
    """The rows ``uri`` names, as its plugin has them now.

    Raises:
        DataSourceError: No plugin gives them, or it could not.
    """

    record, name = await asyncio.to_thread(plugin_giving, app, session_id, scheme_of(uri))
    rows = await read_data(app, session_id, record, name, {"uri": uri})
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise DataSourceError("data_source_failed", f"{name} gives a list of rows", 502)
    return rows


def _now(reading: Coroutine[Any, Any, Any]) -> Any:
    """What ``reading`` gives, for a caller that cannot wait: on a loop of its own."""

    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, reading).result()


def read_rows_now(app: Any, session_id: str, uri: str) -> list[dict[str, Any]]:
    """:func:`read_rows` for a caller that cannot wait."""

    return _now(read_rows(app, session_id, uri))


def data_now(
    app: Any, session_id: str, record: PluginRecord, name: str, request: dict[str, Any]
) -> Any:
    """:func:`read_data` for a caller that cannot wait."""

    return _now(read_data(app, session_id, record, name, request))


def rows_table(rows: list[dict[str, Any]]) -> Any:
    """The rows as an Arrow table. A column whose values mix numbers and text is text."""

    import pyarrow as pa  # noqa: PLC0415

    data: dict[str, list[Any]] = {}
    for name in dict.fromkeys(key for row in rows for key in row):
        values = [row.get(name) for row in rows]
        present = [value for value in values if value is not None]
        flags = all(isinstance(value, bool) for value in present)
        numbers = all(
            isinstance(value, int | float) and not isinstance(value, bool) for value in present
        )
        if present and numbers:
            values = [None if value is None else float(value) for value in values]
        elif present and not flags:
            values = [value if isinstance(value, str | None) else str(value) for value in values]
        data[name] = values
    return pa.table(data)


def query_rows(rows: list[dict[str, Any]], body: DataSourceQuery, limit: int) -> dict[str, Any]:
    """The answer of a table query over ``rows`` (off the event loop)."""

    import pyarrow.parquet as pq  # noqa: PLC0415

    from clio_agent.gact.artifacts.table_query import (  # noqa: PLC0415
        QueryCancellation,
        compute_processed_table,
        page_processed_table,
    )

    query = TableQueryRequest.model_validate(
        body.model_dump(exclude={"uri", "session_id"}, exclude_none=True)
    )
    if not any(rows):  # no columns to ask about yet: the view fills once there are rows
        names = list(query.columns or [])
        return {
            "uri": body.uri,
            "schema": [{"name": name, "type": "null"} for name in names],
            "columns": {name: [] for name in names},
            "totalRows": 0,
            "matchedRows": 0,
            "returnedRows": 0,
            "truncated": False,
            "offset": query.offset or 0,
            "downsample": None,
            "empty": "data_source_empty",
            "cached": False,
        }
    with tempfile.TemporaryDirectory(prefix="clio-data-source-") as folder:
        path = Path(folder) / "rows.parquet"
        pq.write_table(rows_table(rows), path)
        processed = compute_processed_table(
            path,
            "parquet",
            query,
            limit=limit,
            cancellation=QueryCancellation(cancel_event=threading.Event()),
        )
        found = page_processed_table(processed, offset=query.offset or 0, limit=limit)
    return {"uri": body.uri, **found, "cached": False}


def register_data_source_routes(app: "FastAPI") -> None:
    """``POST /v1/data-sources/table-query``."""

    from clio_agent.gact.routes.artifact_table_preview import _error  # noqa: PLC0415
    from clio_agent.gact.routes.artifact_table_query import _effective_limit  # noqa: PLC0415

    @app.post("/v1/data-sources/table-query")
    async def data_source_query(body: DataSourceQuery) -> dict[str, Any]:
        limit = _effective_limit(body.limit)
        try:
            rows = await read_rows(app, body.session_id, body.uri)
            return await asyncio.to_thread(query_rows, rows, body, limit)
        except DataSourceError as exc:
            raise _error(exc.status, exc.code, str(exc), uri=body.uri) from exc
        except TableQueryError as exc:
            raise _error(exc.status_code, exc.code, exc.message, **exc.details) from exc


__all__ = [
    "DataSourceError",
    "DataSourceQuery",
    "conversation_plugins",
    "data_now",
    "plugin_giving",
    "read_data",
    "read_rows",
    "read_rows_now",
    "register_data_source_routes",
    "scheme_of",
]
