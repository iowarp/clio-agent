"""Which process runs a plugin's code, from its first use to its end, and running a part there.

**One process for each plugin, version and conversation**, and a second one for code that only
reads. A conversation, and not the tree it belongs to, because the fence is the conversation's:
its scratch folder, a flow node's folder, the folders the person granted it, a read-only
subagent. A process for the whole server would be cheaper, and would let what a plugin keeps in
a module reach from one conversation into another. A view opened outside a conversation has the
process of its workspace. Tools marked read-only and data functions run in the second process,
which writes nothing but the plugin's scratch folder: that is why CLIO need not ask for them.

A process starts at the first use and is kept for the next. It ends

* with its conversation and with the server (:func:`~clio_agent.plugin_host._fence.close_programs`);
* after ``plugins.worker_idle_minutes`` without a call;
* when the conversation no longer has the plugin, or has another version of it;
* when what it may write or reach on this computer changed, for example with a folder the
  person granted;
* when a call was stopped and did not end.

The next call starts another. What a killed server left is ended by the next server's start
(:func:`end_leftovers`); a process also ends itself when its server is gone.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent import conf
from clio_agent.hooks._worker import (
    MARK,
    PartFailed,
    PluginWorker,
    Serving,
    WorkerProblem,
    WorkerUnavailable,
)
from clio_agent.hooks._worker_messages import PartKind
from clio_agent.runtime import trace

if TYPE_CHECKING:
    from clio_agent.plugin_host import ServerHost
    from clio_agent.plugin_host._scope import HostScope

logger = logging.getLogger(__name__)

#: Seconds between two looks at which processes are still wanted.
_LOOK_S = 5.0
#: How often a waiting call looks whether it was stopped.
_POLL_S = 0.05


class CallStopped(Exception):  # noqa: N818 - says what happened, as ``HookStopped`` does
    """The turn was stopped while the plugin's code ran."""


def idle_minutes() -> float:
    """Minutes a plugin's process waits for its next call before it is ended."""

    return conf.resolve(
        "plugins.worker_idle_minutes",
        env="CLIO_PLUGINS_WORKER_IDLE_MINUTES",
        default=10.0,
        cast=float,
    )


@dataclass(frozen=True)
class _For:
    """Whose process it is."""

    #: The conversation, or for a view outside one its workspace.
    session_id: str
    workspace_id: str
    marketplace: str
    plugin: str
    writes: bool


@dataclass(frozen=True)
class _Shape:
    """What a process was started with. Another one needs another process."""

    root: Path
    folder: Path
    writes: tuple[Path, ...]
    #: The files a view has open, where the process reads only what is listed for it.
    opened: tuple[Path, ...]
    #: The services on this computer and its network it may reach.
    near: tuple[tuple[str, int], ...]


@dataclass(eq=False)
class _Slot:
    """The place of one process: calls that come while it starts wait for that start."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    worker: PluginWorker | None = None
    shape: _Shape | None = None
    app: Any = None
    #: The conversation has the plugin. A viewer may open there without that.
    follows: bool = False


_SLOTS: dict[_For, _Slot] = {}
_LOCK = threading.Lock()
_LOOKING: threading.Thread | None = None


def worker_for(host: ServerHost, stopped: threading.Event | None = None) -> PluginWorker:
    """The running process for ``host``, started when there is none.

    It may wait for the plugin's packages, and for a person where nothing can confine the
    process. Not for an event loop's thread.

    Raises:
        WorkerUnavailable: There is none, and why.
    """

    scope = host.scope
    if scope.root is None:
        raise WorkerUnavailable(
            WorkerProblem.plugin_worker_not_started, f"the plugin {scope.plugin} is not installed"
        )
    from clio._host_rules import HostAccess  # noqa: PLC0415

    key = _For(
        scope.session_id,
        "" if scope.session_id else scope.workspace_id,
        scope.marketplace,
        scope.plugin,
        scope.access is HostAccess.full,
    )
    shape = _shape(scope)
    while True:
        with _LOCK:
            slot = _SLOTS.setdefault(key, _Slot(app=scope.app))
            _look()
        with slot.lock:
            if _SLOTS.get(key) is not slot:
                continue  # it was cleared away before this call had it
            worker = slot.worker
            if worker is not None and worker.alive and slot.shape == shape:
                worker.last_used = time.monotonic()
                return worker
            if worker is not None and worker.alive:
                _let_go(worker)
            slot.worker, slot.shape = None, shape
            slot.follows = bool(key.session_id) and _has_plugin(key, slot)
            slot.worker = _started(host, shape, stopped)
            return slot.worker


def _shape(scope: HostScope) -> _Shape:
    from clio_agent.plugin_host._fence import PluginFence  # noqa: PLC0415
    from clio_agent.runtime.read_profiles import strict_for_plugin  # noqa: PLC0415

    assert scope.root is not None
    fence = PluginFence(scope)
    listed = scope.file is not None and strict_for_plugin(scope.plugin)
    opened = tuple(scope.file.files.values()) if listed and scope.file is not None else ()
    return _Shape(scope.root, fence.folder(), fence.writes(), opened, fence.near())


def _started(
    host: ServerHost, shape: _Shape, stopped: threading.Event | None, *, bare: bool = False
) -> PluginWorker:
    """A new process for ``host``; ``bare`` without the packages of its plugin."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.approval_wait_timing import track_startup  # noqa: PLC0415
    from clio_agent.gact.code_mode.kernels import start_timeout_s  # noqa: PLC0415
    from clio_agent.plugin_host._fence import PluginFence  # noqa: PLC0415
    from clio_agent.plugins.own_access import NotAllowedError, allow_start  # noqa: PLC0415
    from clio_agent.plugins.worker_environment import (  # noqa: PLC0415
        PluginPackagesError,
        bare_environment,
        environment_for,
    )

    scope = host.scope
    try:
        allow_start(scope)
    except NotAllowedError as exc:
        raise WorkerUnavailable(
            WorkerProblem.plugin_worker_refused, f"{exc} ({exc.reason})"
        ) from exc
    needs = scope.declaration.requirements if scope.declaration is not None else ()
    with track_startup("plugin_worker", label=f"{scope.plugin} plugin"):
        try:
            store = plugin_service(scope.app).store
            whose = (scope.marketplace, scope.plugin, shape.root)
            environment = (
                bare_environment(*whose) if bare else environment_for(store, *whose, needs)
            )
        except (PluginPackagesError, OSError) as exc:
            raise WorkerUnavailable(
                WorkerProblem.plugin_worker_packages,
                f"{_needed(scope.plugin, needs)}: {exc}",
            ) from exc
        try:
            npm = None if bare else PluginFence(scope).npm()
        except (PluginPackagesError, OSError) as exc:
            raise WorkerUnavailable(
                WorkerProblem.plugin_worker_packages,
                f"{scope.plugin} needs npm packages that are not ready on this computer: {exc}",
            ) from exc
        worker = PluginWorker.start(
            host, environment, folder=shape.folder, writes=shape.writes, npm=npm
        )
        worker.until_ready(start_timeout_s(), stopped)
    return worker


def _needed(plugin: str, requirements: Sequence[str]) -> str:
    """What is missing, by the names of the packages the plugin states."""

    from packaging.requirements import InvalidRequirement, Requirement  # noqa: PLC0415

    try:
        names = [Requirement(text).name for text in requirements]
    except InvalidRequirement:
        names = []
    if not names:
        return f"the Python environment of {plugin} is not there"
    said = " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))
    return f"{plugin} needs Python packages that are not ready on this computer ({said})"


# --------------------------------------------------------------------------- #
# running a part
# --------------------------------------------------------------------------- #


async def run_in_worker(
    host: ServerHost,
    kind: PartKind,
    name: str,
    arguments: Mapping[str, Any],
    *,
    module: str,
    attr: str,
) -> Any:
    """What the part gave back, as data. Cancelling this stops the call.

    Args:
        host: The host of this run (:func:`clio_agent.plugin_host.host_for`), made in the
            context the code runs for.
        kind: What kind of part it is.
        name: Its name, for messages.
        arguments: As :class:`~clio_agent.hooks._worker_messages.PartKind` says.
        module: Its file, from the folder the plugin's Python is in.
        attr: Its name in the file.

    Raises:
        PartFailed: The code raised, or gave back what is not data.
        WorkerUnavailable: Its process is not there, or ended while it ran.
        WireError: The arguments are not data.
    """

    worker = await asyncio.to_thread(worker_for, host)
    serving = worker.call(host, kind, name, arguments, module=module, attr=attr)
    try:
        # Shielded: only the process's own answer says that a stopped call is over.
        return await asyncio.wrap_future(_view(serving))
    except asyncio.CancelledError:
        worker.cancel(serving)
        raise


def takes_now(host: ServerHost, name: str, *, module: str, attr: str) -> Any:
    """What a tool takes, and its time limit. It does not wait for the plugin's packages when
    they are not installed yet: a file that imports them inside its functions answers without.

    Raises:
        PartFailed: Its file cannot be imported.
        WorkerUnavailable: Its process is not there.
    """

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.plugins.worker_environment import packages_installed  # noqa: PLC0415

    scope = host.scope
    needs = scope.declaration.requirements if scope.declaration is not None else ()
    if scope.root is not None and needs:
        store = plugin_service(scope.app).store
        if not packages_installed(store, scope.marketplace, scope.plugin, scope.root, needs):
            # A process for this one question: the plugin's own has its packages.
            worker = _started(host, _shape(scope), None, bare=True)
            try:
                asked = worker.call(host, PartKind.schema, name, {}, module=module, attr=attr)
                return asked.answer.result()
            except PartFailed as failed:
                logger.info(
                    "plugin schema waits for packages reason=%s plugin=%s tool=%s: %s",
                    *(failed.code or failed.reason, scope.plugin, name, failed),
                )
            finally:
                worker.end("answered")
    return run_in_worker_now(host, PartKind.schema, name, {}, module=module, attr=attr)


def _view(serving: Serving) -> concurrent.futures.Future[Any]:
    """The answer, as a future that can be cancelled without cancelling the call's own."""

    seen: concurrent.futures.Future[Any] = concurrent.futures.Future()

    def copy(done: concurrent.futures.Future[Any]) -> None:
        if not seen.set_running_or_notify_cancel():
            return
        if (problem := done.exception()) is not None:
            seen.set_exception(problem)
        else:
            seen.set_result(done.result())

    serving.answer.add_done_callback(copy)
    return seen


def run_in_worker_now(
    host: ServerHost,
    kind: PartKind,
    name: str,
    arguments: Mapping[str, Any],
    *,
    module: str,
    attr: str,
    timeout: float | None = None,
    stopped: threading.Event | None = None,
) -> Any:
    """:func:`run_in_worker` for a caller that waits on its own thread.

    ``timeout`` is the limit of the code itself: starting its process does not count.

    Raises:
        TimeoutError: It took longer than ``timeout`` seconds.
        CallStopped: ``stopped`` was set first.
    """

    worker = worker_for(host, stopped)
    serving = worker.call(host, kind, name, arguments, module=module, attr=attr)
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        waits = [_POLL_S] if stopped is not None else []
        waits += [max(0.0, deadline - time.monotonic())] if deadline is not None else []
        if concurrent.futures.wait([serving.answer], min(waits, default=None)).done:
            return serving.answer.result()
        if stopped is not None and stopped.is_set():
            worker.cancel(serving)
            raise CallStopped
        if deadline is not None and time.monotonic() >= deadline:
            worker.cancel(serving)
            raise TimeoutError(f"it took longer than its {timeout:g} seconds")


# --------------------------------------------------------------------------- #
# ending them
# --------------------------------------------------------------------------- #


def _let_go(worker: PluginWorker) -> None:
    """End a process that gets no new calls, once those that run are done."""

    def wait() -> None:
        while worker.alive and worker.busy:
            time.sleep(_POLL_S * 4)
        worker.end("replaced")

    threading.Thread(target=wait, name="clio-plugin-replaced", daemon=True).start()


def _look() -> None:
    """Have a thread look which processes are still wanted, while there are any."""

    global _LOOKING  # noqa: PLW0603 - one for the server
    if _LOOKING is None or not _LOOKING.is_alive():
        _LOOKING = threading.Thread(target=_looking, name="clio-plugin-workers", daemon=True)
        _LOOKING.start()


def _looking() -> None:
    global _LOOKING  # noqa: PLW0603
    while True:
        time.sleep(_LOOK_S)
        end_unwanted()
        with _LOCK:
            if not _SLOTS:
                _LOOKING = None
                return


def end_unwanted() -> None:
    """End each process that no conversation will use again."""

    with _LOCK:
        slots = list(_SLOTS.items())
    for key, slot in slots:
        if not slot.lock.acquire(blocking=False):
            continue  # it is starting
        try:
            worker = slot.worker
            why = "" if worker is None or not worker.alive else _unwanted(key, slot, worker)
            if worker is not None and worker.alive and not why:
                continue
            slot.worker = None
            with _LOCK:
                if _SLOTS.get(key) is slot:
                    del _SLOTS[key]
        finally:
            slot.lock.release()
        if worker is not None and why:
            worker.end(why)


def _unwanted(key: _For, slot: _Slot, worker: PluginWorker) -> str:
    if slot.follows and not _has_plugin(key, slot):
        return "plugin_left_the_conversation"
    if not worker.busy and time.monotonic() - worker.last_used > idle_minutes() * 60:
        return "idle"
    return ""


def _has_plugin(key: _For, slot: _Slot) -> bool:
    from clio_agent.plugin_host._declared import installed  # noqa: PLC0415

    if slot.app.state.sessions.get(key.session_id) is None:
        return False
    row = installed(slot.app, key.session_id, key.plugin)
    return row is not None and slot.shape is not None and row.root == slot.shape.root


def workers() -> list[PluginWorker]:
    """The processes that run now."""

    with _LOCK:
        slots = list(_SLOTS.values())
    return [slot.worker for slot in slots if slot.worker is not None and slot.worker.alive]


def end_leftovers() -> int:
    """End what servers that are gone left behind; how many processes that were.

    A process and all it started carry the server they are of in :data:`MARK`.
    """

    import psutil  # noqa: PLC0415

    from clio_agent.arc.pid_identity import pid_alive  # noqa: PLC0415

    ended = 0
    for process in psutil.process_iter():
        try:
            marked = process.environ().get(MARK, "")
            server, _, began = marked.partition(":")
            if not server or pid_alive(int(server), float(began) if began else None):
                continue
            process.kill()
        except (psutil.Error, OSError, ValueError):
            continue  # it ended, or is somebody else's
        ended += 1
    if ended:
        trace.event("PLUGIN-WORKER", "leftovers ended count=%d", ended)
    return ended


__all__ = [
    "CallStopped",
    "end_leftovers",
    "end_unwanted",
    "idle_minutes",
    "run_in_worker",
    "run_in_worker_now",
    "takes_now",
    "worker_for",
    "workers",
]
