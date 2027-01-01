"""CLIO's server inside this process: ``Local(in_process=True)``.

:class:`StreamingASGITransport` runs an ASGI application on an event loop of its own, on
a background thread, and hands each response to the synchronous client as the application
produces it, so an endless event stream can be read and closed. It runs the application's
start-up and shutdown, as a web server does.

:class:`InProcessServer` is that transport with CLIO's own server behind it, built as
``clio-agent serve`` builds it. It loads server code only when started. What it changes in
this process, for as long as it runs:

- **Environment.** ``CLIO_*`` variables hold the server's settings (its home, the keys it
  was given). They are put back at close.
- **Logging.** What the server logs goes to a file in its home's state folder
  (:mod:`clio_agent.client.server_log`); the script's logging stays as it is.
- **The write fence** is resolved for this process, once per start, and confines the
  child processes the *server* starts; this process itself is not confined.
- **Signals.** No handler is installed: an interrupt goes to the script, which closes the
  client.

A process runs one CLIO server, once: the storage client underneath attaches once per
process and cannot attach again after the server let its daemon go. Keep the client open
for as long as the program needs it.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import queue
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from clio_agent.client.server_log import ServerLog, mark_server_thread, serving
from clio_agent.launch_settings import STARTED_BY_SCRIPT_ENV

_DONE = object()
#: Seconds the application's own start-up, and its shutdown, may take.
LIFESPAN_TIMEOUT_S = 300.0
#: Markers of a server another program owns. Inherited, they would let that program's
#: routes stop this process.
_OWNER_MARKERS = (
    "CLIO_DESKTOP_MANAGED",
    "CLIO_SERVE_MANAGED",
    "CLIO_STOP_WITH_LAST_CLIENT",
    "CLIO_LINGER_S",
    # The API port. clio-core reads the same name for its own (``clio_agent.server_port``).
    "CLIO_PORT",
)


class LifespanFailed(RuntimeError):
    """The application reported that its start-up failed."""


class StreamingASGITransport(httpx.BaseTransport):
    """A synchronous httpx transport running an ASGI app on a background event loop.

    The response is returned as soon as the app sends its headers; the body follows as
    the app produces it. Background tasks a request starts keep running on the same loop.

    Args:
        app: The ASGI application. Its start-up has finished when the constructor returns.
        start_timeout_s: Seconds a response may take to start when the request sets no
            read timeout.
        lifespan_timeout_s: Seconds the app's start-up and its shutdown may each take.
        headers: Headers added to every request that does not carry them.

    Raises:
        LifespanFailed: The app's start-up failed.
        TimeoutError: The app's start-up did not finish in time.
    """

    def __init__(
        self,
        app: Any,
        *,
        start_timeout_s: float = 30.0,
        lifespan_timeout_s: float = 60.0,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self._app = app
        self._start_timeout_s = start_timeout_s
        self._lifespan_timeout_s = lifespan_timeout_s
        self._headers = {k.lower().encode(): v.encode() for k, v in (headers or {}).items()}
        self._closed = False
        self._loop = asyncio.new_event_loop()
        self._loop.set_default_executor(
            ThreadPoolExecutor(thread_name_prefix="asyncio", initializer=mark_server_thread)
        )
        self._thread = threading.Thread(
            target=self._run_loop, name="clio-in-process-server", daemon=True
        )
        self._thread.start()
        # The app's lifespan runs here, as under uvicorn: startup binds the turn
        # runner to this loop, and shutdown (in close) drains in-flight turns.
        self._lifespan_events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._lifespan_done = {"startup": threading.Event(), "shutdown": threading.Event()}
        self._lifespan_failure: dict[str, str] = {}
        self._lifespan_task = serving(
            asyncio.run_coroutine_threadsafe, self._lifespan(), self._loop
        )
        self._lifespan_task.add_done_callback(self._lifespan_ended)
        try:
            self._send_lifespan("startup")
        except BaseException:
            self._stop_loop()
            raise

    async def _lifespan(self) -> None:
        async def receive() -> dict[str, Any]:
            return await self._lifespan_events.get()

        async def send(message: dict[str, Any]) -> None:
            _, phase, outcome = message["type"].split(".")  # lifespan.startup.complete
            if outcome == "failed":
                self._lifespan_failure[phase] = str(message.get("message") or "no reason given")
            self._lifespan_done[phase].set()

        await self._app({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send)

    def _lifespan_ended(self, task: Any) -> None:
        """The lifespan returned: whatever phase was awaited is over, well or not."""

        error = None if task.cancelled() else task.exception()
        for phase, done in self._lifespan_done.items():
            if not done.is_set():
                if error is not None:
                    self._lifespan_failure.setdefault(phase, f"{type(error).__name__}: {error}")
                done.set()

    def _send_lifespan(self, phase: str) -> None:
        self._loop.call_soon_threadsafe(
            self._lifespan_events.put_nowait, {"type": f"lifespan.{phase}"}
        )
        if not self._lifespan_done[phase].wait(self._lifespan_timeout_s):
            raise TimeoutError(
                f"the application's {phase} did not finish within {self._lifespan_timeout_s:g} s"
            )
        if phase in self._lifespan_failure:
            raise LifespanFailed(
                f"the application's {phase} failed: {self._lifespan_failure[phase]}"
            )

    def _run_loop(self) -> None:
        mark_server_thread()
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _stop_loop(self) -> None:
        self._closed = True
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        if not self._thread.is_alive():
            self._loop.close()

    def close(self) -> None:
        """Run the app's shutdown and stop its loop (once; later calls do nothing)."""

        if self._closed:
            return
        try:
            self._send_lifespan("shutdown")
        finally:
            self._stop_loop()

    def _request_headers(self, request: httpx.Request) -> list[tuple[bytes, bytes]]:
        given = [(key.lower(), value) for key, value in request.headers.raw]
        names = {key for key, _ in given}
        return given + [(k, v) for k, v in self._headers.items() if k not in names]

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self._closed:
            raise httpx.ConnectError("the server in this process was stopped", request=request)
        body = request.read()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": request.method,
            "scheme": request.url.scheme,
            "path": request.url.path,
            # ASGI raw_path excludes the query string; httpx's includes it.
            "raw_path": request.url.raw_path.split(b"?", 1)[0],
            "query_string": request.url.query,
            "headers": self._request_headers(request),
            # This machine: what only a caller here may do works in a script too.
            "server": ("in-process", None),
            "client": ("127.0.0.1", 0),
            "root_path": "",
        }
        timeouts = request.extensions.get("timeout") or {}
        read_timeout_s = timeouts.get("read")
        start_timeout_s = max(self._start_timeout_s, read_timeout_s or 0.0)

        started = threading.Event()
        meta: dict[str, Any] = {}
        chunks: queue.Queue[Any] = queue.Queue()
        disconnected = asyncio.Event()

        async def receive() -> dict[str, Any]:
            if not meta.get("body_sent"):
                meta["body_sent"] = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                meta["status"] = message["status"]
                meta["headers"] = message.get("headers", [])
                started.set()
            elif message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                if chunk:
                    chunks.put(chunk)
                if not message.get("more_body", False):
                    chunks.put(_DONE)

        future = serving(
            asyncio.run_coroutine_threadsafe, self._app(scope, receive, send), self._loop
        )

        def _on_done(f: Any) -> None:
            if not f.cancelled() and f.exception() is not None:
                chunks.put(f.exception())
            chunks.put(_DONE)
            started.set()

        future.add_done_callback(_on_done)

        if not started.wait(start_timeout_s):
            future.cancel()
            raise httpx.ReadTimeout(
                f"the server in this process sent no response within {start_timeout_s:g} s",
                request=request,
            )
        if "status" not in meta:
            # The app crashed before http.response.start.
            exc = None if future.cancelled() else future.exception()
            raise exc if exc is not None else RuntimeError("ASGI app sent no response")

        stream = _QueueByteStream(
            chunks, future, self._loop, disconnected, read_timeout_s=read_timeout_s or 60.0
        )
        return httpx.Response(
            status_code=meta["status"],
            headers=meta["headers"],
            stream=stream,
            request=request,
        )


class _QueueByteStream(httpx.SyncByteStream):
    """A response body read from the queue the application writes to."""

    def __init__(
        self,
        chunks: queue.Queue[Any],
        future: Any,
        loop: asyncio.AbstractEventLoop,
        disconnected: asyncio.Event,
        *,
        read_timeout_s: float,
    ) -> None:
        self._chunks = chunks
        self._future = future
        self._loop = loop
        self._disconnected = disconnected
        self._read_timeout_s = read_timeout_s

    def __iter__(self) -> Iterator[bytes]:
        while True:
            try:
                item = self._chunks.get(timeout=self._read_timeout_s)
            except queue.Empty:
                raise httpx.ReadTimeout(
                    f"the server in this process sent nothing for {self._read_timeout_s:g} s"
                ) from None
            if item is _DONE:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    def close(self) -> None:
        with contextlib.suppress(RuntimeError):  # the loop is closed: the app has stopped
            self._loop.call_soon_threadsafe(self._disconnected.set)
        self._future.cancel()


# --------------------------------------------------------------------------- #
# CLIO's own server
# --------------------------------------------------------------------------- #

_starting = threading.Lock()
#: Whether a server started in this process, running or closed (see the module docstring).
_used = False


class InProcessUnavailable(RuntimeError):
    """This process runs a CLIO server already, or ran one that was closed."""


class InProcessServer(httpx.BaseTransport):
    """CLIO's server in this process, as an httpx transport.

    Nothing starts until :meth:`start`. :meth:`close` runs the server's normal shutdown
    (turns drained, stores flushed, its child processes ended) and puts the environment
    back.
    """

    def __init__(self) -> None:
        self._transport: StreamingASGITransport | None = None
        self._restore: Callable[[], None] = lambda: None
        self._log = ServerLog()

    @property
    def log_path(self) -> str:
        """The server's log file; empty before it started, or when it has none."""

        return str(self._log.path or "")

    def start(self, *, env: Mapping[str, str], unset: tuple[str, ...] = ()) -> None:
        """Build the server as ``clio-agent serve`` does and run its start-up.

        Args:
            env: Variables set while the server runs.
            unset: Variables removed while the server runs.

        Raises:
            InProcessUnavailable: A CLIO server runs in this process, or ran in it.
            LifespanFailed: The server's start-up failed.
        """

        global _used  # noqa: PLW0603 - a fact about this process
        with _starting:
            if _used:
                raise InProcessUnavailable(
                    "a process can run one CLIO server, once, and this one already did. Keep "
                    "that client open and share it, or leave in_process=True out to give "
                    "this server a process of its own"
                )
            self._restore = _apply_environment(
                {**env, STARTED_BY_SCRIPT_ENV: "1"}, (*unset, *_OWNER_MARKERS)
            )
            try:
                self._log.open()
                self._transport = serving(_serve_app)
                self._log.built()
            except BaseException:
                self._log.close()
                self._restore()
                raise
            _used = True

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self._transport is None:
            raise httpx.ConnectError("the server in this process is not running", request=request)
        return self._transport.handle_request(request)

    def close(self) -> None:
        transport, self._transport = self._transport, None
        if transport is None:
            return
        try:
            transport.close()
        finally:
            self._log.close()
            self._restore()


def _apply_environment(env: Mapping[str, str], unset: tuple[str, ...]) -> Callable[[], None]:
    """Set the server's environment and re-read what depends on it; returns the undo.

    The undo puts back every ``CLIO_*`` variable, since the server exports some of its
    own (its storage client's configuration, for one).
    """

    touched = {*env, *unset}

    def snapshot() -> dict[str, str]:
        return {k: v for k, v in os.environ.items() if k.startswith("CLIO_") or k in touched}

    before = snapshot()
    for name in unset:
        os.environ.pop(name, None)
    os.environ.update(env)
    _reload_settings()

    def restore() -> None:
        for name in snapshot():
            if name not in before:
                del os.environ[name]
        os.environ.update(before)
        _reload_settings()

    return restore


def _reload_settings() -> None:
    """Drop what this process read from the previous environment."""

    from clio_agent import conf  # noqa: PLC0415 - server code loads on start
    from clio_agent.vault.vault import reset_vault  # noqa: PLC0415

    conf.reload()
    reset_vault()


def _serve_app() -> StreamingASGITransport:
    """The steps of ``gact/app.py::run_server`` that belong to a server, not to a process."""

    launched = time.time()
    from clio_agent.client.connection import PolicyNotLoaded  # noqa: PLC0415
    from clio_agent.policy.loader import start_refusal  # noqa: PLC0415

    if refused := start_refusal():
        raise PolicyNotLoaded(refused)
    from clio_agent.gact import server_boot  # noqa: PLC0415
    from clio_agent.gact.app import build_app  # noqa: PLC0415
    from clio_agent.gact.boot_timing import BootTimeline  # noqa: PLC0415
    from clio_agent.gact.providers.boot_selection import explicit_lm_provider  # noqa: PLC0415
    from clio_agent.home_relocation import relocate_home  # noqa: PLC0415
    from clio_agent.runtime import trace  # noqa: PLC0415
    from clio_agent.runtime.installation_tools import adopt_installation_tools  # noqa: PLC0415

    trace.configure(install_handler=False)  # its log is open (server_log.py)
    relocate_home()
    adopt_installation_tools()
    app = build_app()
    app.state.refresh_provider_catalog_on_startup = True
    server_boot.mark_real_server(app)
    app.state.owns_process = False  # the script does: a slow shutdown must not end it
    app.state.want_agent = bool(explicit_lm_provider())
    # Steps are timed from the server's launch; this process started long before.
    app.state.boot_timeline = BootTimeline(started_at=launched)
    token = getattr(app.state, "bearer_token", None)
    return StreamingASGITransport(
        app,
        lifespan_timeout_s=LIFESPAN_TIMEOUT_S,
        headers={"Authorization": f"Bearer {token}"} if token else None,
    )


__all__ = [
    "InProcessServer",
    "InProcessUnavailable",
    "LifespanFailed",
    "StreamingASGITransport",
]
