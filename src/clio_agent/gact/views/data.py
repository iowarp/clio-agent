"""``clio/data``: run one of a plugin's data functions for a page.

A data function reads and changes nothing: its ``PluginHost`` is of
:attr:`~clio_agent.plugin_host.HostAccess.data`, whatever the plugin's class lists. It is no
tool, so no model sees it, and it is not in the call ledger. Another request than a read from
the hosts of the plugin's sign-ins is asked about (:mod:`clio_agent.plugin_host.reach`), and the
time a person takes to answer is not the function's.

``POST .../openings/{opening}/data/{name}`` answers a value as JSON and bytes as they are, with
``X-Clio-Data`` saying which, ``X-Clio-Media-Type`` what the bytes are, and ``X-Clio-Part``
(``<start>/<size>``) which part of something larger. ``ETag`` is of the content.

With ``follow`` in the body, what the function read through its host is kept, and
``X-Clio-Follow`` is the key it is kept under. When one of those things is another
(:mod:`~clio_agent.gact.views.changes`), the app hears the key once and asks again with
``If-None-Match``; asking keeps what is read then. So a function runs again when something it read
has changed, and at no other time.

With ``progress`` in the body, what CLIO gets ready before the function runs is told to the page
as ``view.tool.progress`` under that id: the first use of a plugin installs its packages.

When the request goes away, because the page cancelled it or was closed, the function is stopped
where it runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable, Coroutine, Mapping
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Response

from clio.host import HostReason
from clio.views import ViewBytes
from clio_agent.gact.views.file_reads import opened_paths
from clio_agent.gact.views.follows import followed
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

__all__ = ["DATA_SECONDS", "DataRun", "data_host", "plugin_declaration", "read_data"]

logger = logging.getLogger(__name__)

#: A page waits this long for one result, and then reads ``timed_out``. The time a person is
#: asked something does not count.
DATA_SECONDS = 60.0


@lru_cache(maxsize=128)
def plugin_declaration(root: Path) -> PluginDeclaration:
    """What the plugin installed at ``root`` declares. The folder changes with its version."""
    from clio_agent.plugins.class_reader import PluginClassReader  # noqa: PLC0415
    from clio_agent.plugins.source import PluginSource  # noqa: PLC0415

    return PluginClassReader().read(PluginSource.at(root))


def _check_declared(view: OpenView, name: str) -> None:
    from clio_agent.plugins.declaration import DataPart  # noqa: PLC0415

    _, plugin = view.source.plugin
    declaration = plugin_declaration(view.source.root)
    if not any(part.name == name for part in declaration.of(DataPart)):
        raise ViewProtocolError(
            ViewErrorReason.not_declared,
            f"The {plugin} plugin has no data function named {name}. Its class lists them "
            "in data = [...].",
        )


def data_host(app: Any, opened: OpenedView, name: str) -> ServerHost:
    """The host of the data function ``name`` for ``opened``. It reads stores."""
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
        declaration=plugin_declaration(view.source.root),
        marketplace=marketplace,
        root=view.source.root,
        file=OpenedFile(opened_paths(app, view), file.media_type) if file else None,
        opened=opened,
    )


def _encoded(name: str, result: Any) -> tuple[bytes, dict[str, str]]:
    """The result as its body, and the headers that say what it is."""
    if isinstance(result, bytes | bytearray | memoryview):
        result = ViewBytes(bytes(result))
    headers = {"X-Clio-Data": "value"}
    if isinstance(result, ViewBytes):
        body = bytes(result.content)
        headers = {"X-Clio-Data": "bytes", "X-Clio-Media-Type": result.media_type}
        if result.start or result.size is not None:
            size = result.size if result.size is not None else "*"
            headers["X-Clio-Part"] = f"{result.start}/{size}"
    else:
        try:
            body = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        except (TypeError, ValueError) as exc:
            raise ViewProtocolError(
                ViewErrorReason.plugin_failed,
                f"{name} returned something that is neither plain data nor bytes: {exc}",
            ) from exc
    if len(body) > MAX_TRANSFER_BYTES:
        raise ViewProtocolError(
            ViewErrorReason.too_large,
            f"{name} returned {len(body)} bytes, and a page takes {MAX_TRANSFER_BYTES}. "
            "Return a part of it, with clio.ViewBytes(..., start=, size=).",
        )
    return body, headers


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


class DataRun:
    """One run of a data function, where its plugin's code runs. It is waited for on a loop of
    its own, so what it holds up is no one else, and can be stopped from another thread."""

    def __init__(
        self,
        host: Callable[[], ServerHost],
        name: str,
        request: Mapping[str, Any],
        seconds: float,
        waits: PersonWaits | None = None,
        told: Callable[[str], None] | None = None,
    ) -> None:
        """Make the run.

        Args:
            host: Makes the host it runs with; it reads stores.
            name: The function's name.
            request: What it is asked with.
            seconds: Its time, without what starting its plugin takes.
            waits: How long a person was waited for, which does not count.
            told: Hears what is got ready before it runs, in words for a person.
        """
        self._host, self._name, self._request = host, name, dict(request)
        self._seconds, self._waits = seconds, waits
        self._told = told or (lambda message: None)
        self._lock = threading.Lock()
        self._stopped = False
        self._task: asyncio.Task[Any] | None = None

    def stop(self) -> None:
        """Stop it: nobody waits for the answer any more."""
        with self._lock:
            self._stopped = True
            task = self._task
        if task is not None:
            with contextlib.suppress(RuntimeError):  # it ended just now, and its loop with it
                task.get_loop().call_soon_threadsafe(task.cancel)

    async def _call(self) -> Any:
        from clio_agent.gact.agents.tool_progress import progress_to  # noqa: PLC0415
        from clio_agent.plugin_host._scope import PersonWaits  # noqa: PLC0415
        from clio_agent.plugins.declaration import PartKind  # noqa: PLC0415
        from clio_agent.plugins.running import ready_to_run, run_part  # noqa: PLC0415

        with self._lock:
            self._task = asyncio.current_task()
            if self._stopped:
                raise asyncio.CancelledError
        host = self._host()
        with progress_to(self._told):
            await ready_to_run(host)
        work = run_part(host, PartKind.data, self._name, {"request": self._request})
        return await _within(work, self._seconds, self._waits or PersonWaits())

    def value(self) -> Any:
        """What the function returned. Not for an event loop's thread.

        Raises:
            TimeoutError: It took longer than its time.
            Exception: As :func:`~clio_agent.plugins.running.run_part`.
        """
        return asyncio.run(self._call())

    async def answered(self) -> Any:
        """:meth:`value` for an event loop. Cancelling this stops the function."""
        try:
            # Its own context: a data function runs in no turn.
            return await asyncio.to_thread(contextvars.Context().run, self.value)
        except asyncio.CancelledError:
            self.stop()
            raise


#: What the person did not allow is said in their words. By the host's reason: what the plugin's
#: author reads beside it.
_NOT_ALLOWED: dict[str, str] = {
    HostReason.method_not_allowed: "A data function sends GET and HEAD by itself, and the person "
    "is asked about another method. Give the plugin a tool for it, and call that from the page.",
    HostReason.host_not_allowed: "The person is asked about a host the plugin does not list. "
    "The hosts in network on its class are on the card they accept.",
    HostReason.stopped: "The request needed the person's answer, and went without it.",
}


def _refusal(view: OpenView, name: str, exc: Exception) -> ViewProtocolError:
    """What the page reads of a function that gave nothing."""
    from clio.host import HostError  # noqa: PLC0415
    from clio_agent.hooks._worker import WorkerProblem  # noqa: PLC0415
    from clio_agent.hooks._worker_messages import ErrorReason  # noqa: PLC0415
    from clio_agent.plugins.code import PluginCodeError  # noqa: PLC0415
    from clio_agent.plugins.running import PartFailed, WorkerUnavailable  # noqa: PLC0415

    reasons = ViewErrorReason
    if isinstance(exc, TimeoutError):
        return ViewProtocolError(
            reasons.timed_out, f"{name} did not answer within {DATA_SECONDS:g} seconds."
        )
    where = exc.where if isinstance(exc, PartFailed) else ""
    logger.warning(
        "view data failed view=%s name=%s at=%s", view.opening.view, name, where, exc_info=exc
    )
    if isinstance(exc, WorkerUnavailable):
        died = exc.problem is WorkerProblem.plugin_worker_died
        reason = reasons.plugin_stopped if died else reasons.plugin_failed
        return ViewProtocolError(reason, f"{name}: {exc}")
    if isinstance(exc, PartFailed) and exc.reason is ErrorReason.too_large:
        return ViewProtocolError(
            reasons.too_large, f"{name}: {exc}, with clio.ViewBytes(..., start=, size=)."
        )
    host = exc.code if isinstance(exc, PartFailed) and exc.reason is ErrorReason.host else ""
    host = str(exc.reason) if isinstance(exc, HostError) else host
    if host in _NOT_ALLOWED:
        return ViewProtocolError(
            reasons.refused, f"{str(exc).rstrip('.')}.", f"{name}: {_NOT_ALLOWED[host]}"
        )
    if host == HostReason.read_only:
        return ViewProtocolError(
            reasons.read_only,
            f"{name}: {exc}. Give the plugin a tool for it, and call that from the page.",
        )
    if host or isinstance(exc, PluginCodeError):
        return ViewProtocolError(reasons.plugin_failed, f"{name}: {exc}")
    if isinstance(exc, PartFailed):
        said = f" failed: {exc.code}: {exc}" if exc.reason is ErrorReason.raised else f": {exc}"
        return ViewProtocolError(reasons.plugin_failed, f"{name}{said}")
    # The plugin's own words; the traceback is for the log.
    return ViewProtocolError(reasons.plugin_failed, f"{name} failed: {type(exc).__name__}: {exc}")


async def read_data(app: Any, view: OpenView, name: str, body: Any, *, known: str) -> Response:
    """Answer one read of a data function. Cancelling this stops the function.

    Args:
        app: The app.
        view: The opening.
        name: The function's name.
        body: ``{"args": {...}, "follow": true, "progress": "<id>"}``.
        known: The request's ``If-None-Match``.

    Raises:
        ViewProtocolError: ``invalid_request``, ``not_declared``, ``timed_out``, ``too_large``,
            ``read_only`` (it tried to change something), ``refused`` (the person did not allow
            a request of it), ``plugin_stopped`` (its process
            ended) or ``plugin_failed``, with a message for a person.
    """
    from clio_agent.gact.views import tool_progress  # noqa: PLC0415
    from clio_agent.plugin_host._scope import OpenedView  # noqa: PLC0415

    fields = dict(body) if isinstance(body, dict) else {}
    token, began = fields.pop("progress", None), time.monotonic()
    asked = read_model(DataParams, "clio/data", {**fields, "name": name})
    opened = OpenedView(view)

    def host() -> ServerHost:
        _check_declared(view, name)
        return data_host(app, opened, name)

    def told(message: str) -> None:
        if isinstance(token, str) and token:
            at = round(time.monotonic() - began, 1)
            tool_progress.tell(app, view.opening.id, token, at, message=message)

    run = DataRun(host, name, asked.args, DATA_SECONDS, opened.waits, told)
    try:
        result = await run.answered()
    except ViewProtocolError:
        raise
    except Exception as exc:
        raise _refusal(view, name, exc) from exc
    data, said = await asyncio.to_thread(_encoded, name, result)
    tag = f'"{hashlib.sha256(json.dumps(said).encode() + data).hexdigest()}"'
    headers = {"ETag": tag, "Cache-Control": "no-store", **said}
    if asked.follow:
        headers["X-Clio-Follow"] = followed(app).keep(view, asked, opened.reads.all())
    if known == tag:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type="application/octet-stream", headers=headers)
