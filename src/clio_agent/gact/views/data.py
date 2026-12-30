"""``clio/data``: run one of a plugin's data functions for a page.

A data function reads and changes nothing: its ``PluginHost`` is of
:attr:`~clio_agent.plugin_host.HostAccess.data`, whatever the plugin's class lists. It is no
tool, so no model sees it, and it is not in the call ledger. Another request than a read from
the hosts of the plugin's sign-ins is asked about (:mod:`clio_agent.plugin_host.reach`), and the
time a person takes to answer is not the function's.

``POST .../openings/{opening}/data/{name}`` answers a value as JSON and bytes as they are, with
``X-Clio-Data`` saying which. ``ETag`` is of the content, so an app that follows a function asks
again with ``If-None-Match`` when :mod:`~clio_agent.gact.views.changes` says that something may
have changed, and tells the page only of a result that is another.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import time
from collections.abc import Coroutine
from functools import lru_cache, partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Response

from clio_agent.gact.views.file_reads import opened_paths
from clio_agent.gact.views.protocol import (
    MAX_TRANSFER_BYTES,
    DataParams,
    ViewErrorReason,
    ViewProtocolError,
    read_model,
)

if TYPE_CHECKING:
    from clio_agent.gact.views.openings import OpenView
    from clio_agent.plugin_host import ServerHost
    from clio_agent.plugin_host._scope import OpenedView, PersonWaits
    from clio_agent.plugins.declaration import PluginDeclaration

__all__ = ["DATA_SECONDS", "read_data"]

logger = logging.getLogger(__name__)

#: A page waits this long for one result, and then reads ``timed_out``. The time a person is
#: asked something does not count.
DATA_SECONDS = 60.0


@lru_cache(maxsize=128)
def _declaration(root: Path) -> PluginDeclaration:
    """What the plugin installed at ``root`` declares. The folder changes with its version."""
    from clio_agent.plugins.class_reader import PluginClassReader  # noqa: PLC0415
    from clio_agent.plugins.source import PluginSource  # noqa: PLC0415

    return PluginClassReader().read(PluginSource.at(root))


def _check_declared(view: OpenView, name: str) -> None:
    from clio_agent.plugins.declaration import DataPart  # noqa: PLC0415

    _, plugin = view.source.plugin
    declaration = _declaration(view.source.root)
    if not any(part.name == name for part in declaration.of(DataPart)):
        raise ViewProtocolError(
            ViewErrorReason.not_declared,
            f"The {plugin} plugin has no data function named {name}. Its class lists them "
            "in data = [...].",
        )


def _host(app: Any, opened: OpenedView, name: str) -> ServerHost:
    from clio_agent.plugin_host import HostAccess, OpenedFile, host_for  # noqa: PLC0415

    view = opened.view
    opening = view.opening
    marketplace, plugin = view.source.plugin
    file = opening.file
    return host_for(
        plugin,
        None,
        opening.session_id or "",
        app=app,
        access=HostAccess.data,
        workspace=opening.workspace_id,
        call="",
        turn="",
        part=name,
        declaration=_declaration(view.source.root),
        marketplace=marketplace,
        root=view.source.root,
        file=OpenedFile(opened_paths(app, view), file.media_type) if file else None,
        opened=opened,
    )


def _encoded(name: str, result: Any) -> tuple[bytes, str]:
    """The result as its body, and what it is: ``value`` or ``bytes``."""
    if isinstance(result, (bytes, bytearray, memoryview)):
        body, kind = bytes(result), "bytes"
    else:
        try:
            body = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        except (TypeError, ValueError) as exc:
            raise ViewProtocolError(
                ViewErrorReason.plugin_failed,
                f"{name} returned something that is neither plain data nor bytes: {exc}",
            ) from exc
        kind = "value"
    if len(body) > MAX_TRANSFER_BYTES:
        raise ViewProtocolError(
            ViewErrorReason.too_large,
            f"{name} returned {len(body)} bytes, and a page takes {MAX_TRANSFER_BYTES}. "
            "Return a part of it.",
        )
    return body, kind


async def _within(work: Coroutine[Any, Any, Any], seconds: float, waits: PersonWaits) -> Any:
    """Await ``work`` for ``seconds``, not counting the time a person is asked something.

    Raises:
        TimeoutError: It took longer; it is stopped.
    """
    task, began = asyncio.ensure_future(work), time.monotonic()
    try:
        while (left := seconds + waits.seconds() - (time.monotonic() - began)) > 0:
            done, _ = await asyncio.wait({task}, timeout=max(left, 0.1))
            if done:
                return task.result()
        raise TimeoutError
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _run(app: Any, view: OpenView, asked: DataParams, seconds: float) -> tuple[bytes, str]:
    """Run the function where its plugin's code runs, waited for on a loop of its own, so what
    it holds up is no one else."""
    from clio.host import HostError  # noqa: PLC0415
    from clio_agent.hooks._worker_messages import ErrorReason  # noqa: PLC0415
    from clio_agent.plugin_host._scope import OpenedView  # noqa: PLC0415
    from clio_agent.plugins.code import PluginCodeError  # noqa: PLC0415
    from clio_agent.plugins.declaration import PartKind  # noqa: PLC0415
    from clio_agent.plugins.running import (  # noqa: PLC0415
        PartFailed,
        WorkerUnavailable,
        ready_to_run,
        run_part,
    )

    _check_declared(view, asked.name)
    try:
        opened = OpenedView(view)
        host = _host(app, opened, asked.name)

        async def call() -> Any:
            await ready_to_run(host)
            work = run_part(host, PartKind.data, asked.name, {"request": dict(asked.args)})
            return await _within(work, seconds, opened.waits)

        result = asyncio.run(call())
    except TimeoutError as exc:
        raise ViewProtocolError(
            ViewErrorReason.timed_out, f"{asked.name} did not answer within {seconds:g} seconds."
        ) from exc
    except (HostError, PluginCodeError, WorkerUnavailable) as exc:
        raise ViewProtocolError(ViewErrorReason.plugin_failed, f"{asked.name}: {exc}") from exc
    except ViewProtocolError:
        raise
    except PartFailed as exc:
        logger.warning(
            "view data failed view=%s name=%s at=%s: %s",
            view.opening.view,
            asked.name,
            exc.where,
            exc,
        )
        said = f" failed: {exc.code}: {exc}" if exc.reason is ErrorReason.raised else f": {exc}"
        raise ViewProtocolError(ViewErrorReason.plugin_failed, f"{asked.name}{said}") from exc
    except Exception as exc:
        # The plugin's own words; the traceback is for the log.
        logger.warning(
            "view data failed view=%s name=%s", view.opening.view, asked.name, exc_info=exc
        )
        raise ViewProtocolError(
            ViewErrorReason.plugin_failed, f"{asked.name} failed: {type(exc).__name__}: {exc}"
        ) from exc
    return _encoded(asked.name, result)


async def read_data(app: Any, view: OpenView, name: str, body: Any, *, known: str) -> Response:
    """Answer one read of a data function.

    Args:
        app: The app.
        view: The opening.
        name: The function's name.
        body: ``{"args": {...}}``.
        known: The request's ``If-None-Match``.

    Raises:
        ViewProtocolError: ``invalid_request``, ``not_declared``, ``timed_out``, ``too_large`` or
            ``plugin_failed``, with a message for a person.
    """
    fields = body if isinstance(body, dict) else {}
    asked = read_model(DataParams, "clio/data", {**fields, "name": name})
    work = partial(_run, app, view, asked, DATA_SECONDS)
    # Its own context: a data function runs in no turn.
    data, kind = await asyncio.to_thread(contextvars.Context().run, work)
    tag = f'"{hashlib.sha256(kind.encode() + data).hexdigest()}"'
    headers = {"ETag": tag, "X-Clio-Data": kind, "Cache-Control": "no-store"}
    if known == tag:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type="application/octet-stream", headers=headers)
