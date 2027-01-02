"""One process of a plugin, on the server's side: calls, uses of the host, and its end.

:class:`PluginWorker` starts :mod:`~clio_agent.hooks.worker_main` in the plugin's environment
and fence, sends it calls, and answers what the plugin's code asks of CLIO with the
``PluginHost`` of the call it asked in. Calls run beside each other. Which plugin has which
process, and for how long, is for :mod:`clio_agent.hooks._workers`.

A call that is stopped is cancelled first. One that does not end within :data:`GRACE_S` ends
the process with everything it started: Python cannot end a function from outside.
"""

from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import contextlib
import contextvars
import json
import os
import subprocess
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from clio_agent.hooks._worker_messages import (
    MAX_LINE,
    READY,
    Call,
    Cancel,
    Error,
    ErrorReason,
    HostCall,
    PartKind,
    Result,
    WireError,
    WorkerMessage,
    decode,
    encode,
)
from clio_agent.runtime import trace

if TYPE_CHECKING:
    from clio_agent.plugin_host import ServerHost
    from clio_agent.plugins.environments import Environment
    from clio_agent.plugins.npm_programs import NpmForPrograms

#: Seconds a stopped call has to end before its process is ended.
GRACE_S = 2.0
#: The variable that marks a plugin's process and all it starts with the server they are of.
MARK = "CLIO_PLUGIN_WORKER_OF"
MAIN = Path(__file__).with_name("worker_main.py")


class WorkerProblem(StrEnum):
    """Why a plugin's code did not run to its end, when that is not the code's own fault."""

    #: Its process could not be started.
    plugin_worker_not_started = "plugin_worker_not_started"
    #: The Python packages it needs are not installed.
    plugin_worker_packages = "plugin_worker_packages"
    #: Nothing can confine it here, and it may not run without that.
    plugin_worker_refused = "plugin_worker_refused"
    #: Its process ended while the call ran.
    plugin_worker_died = "plugin_worker_died"


class WorkerUnavailable(Exception):  # noqa: N818 - says a state, as ``HookStopped`` does
    """A plugin's process is not there to run its code; ``problem`` says why.

    ``where`` is the plugin's own line that ran when the process ended, when that is known.
    """

    def __init__(self, problem: WorkerProblem, message: str, *, where: str = "") -> None:
        super().__init__(message)
        self.problem, self.where = problem, where


class PartFailed(Exception):  # noqa: N818 - as above
    """The plugin's code raised, or gave back what is not data.

    Attributes:
        reason: What kind of failure it is.
        code: The name of the exception, or the reason of a ``HostError``.
        where: The plugin's own line: ``plugin.py:12: return 1 / 0``.
    """

    def __init__(self, error: Error) -> None:
        super().__init__(error.message or error.code or str(error.reason))
        self.reason, self.code, self.where = error.reason, error.code, error.trace


@cache
def _service() -> asyncio.AbstractEventLoop:
    """The event loop that answers the uses of every plugin's host."""

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, name="clio-plugin-hosts", daemon=True).start()
    return loop


@dataclass(eq=False)
class Serving:
    """One call of the plugin's code.

    ``host`` answers for it as long as it runs, or work or a program it began does.
    """

    id: str
    name: str
    host: ServerHost
    context: contextvars.Context
    answer: concurrent.futures.Future[Any] = field(default_factory=concurrent.futures.Future)
    #: The uses of the host that are being answered, by the id of their message.
    asks: dict[str, concurrent.futures.Future[Any]] = field(default_factory=dict)

    @property
    def goes_on(self) -> bool:
        """Work or a program the call began still needs its host."""

        programs = self.host.programs.values()
        return bool(self.host.work) or any(not program.ended for program in programs)


class PluginWorker:
    """One confined process of one plugin."""

    def __init__(self, owned: Any, *, plugin: str, root: Path) -> None:
        self.plugin, self.root = plugin, root
        self.last_used = time.monotonic()
        self._owned = owned
        self._process: subprocess.Popen[bytes] = owned.process
        self._sending, self._lock = threading.Lock(), threading.Lock()
        self._ready: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._calls: dict[str, Serving] = {}
        self._said: collections.deque[str] = collections.deque(maxlen=200)
        self._why = ""
        self._over = threading.Event()
        errors = threading.Thread(target=self._drain, name="clio-plugin-errors", daemon=True)
        errors.start()
        threading.Thread(
            target=self._read, args=(errors,), name="clio-plugin-messages", daemon=True
        ).start()

    @classmethod
    def start(
        cls,
        host: ServerHost,
        environment: Environment,
        *,
        folder: Path,
        writes: tuple[Path, ...],
        npm: NpmForPrograms | None = None,
    ) -> PluginWorker:
        """Start the process of ``host``'s plugin. It takes calls after :meth:`until_ready`.

        Raises:
            WorkerUnavailable: It could not be started.
        """

        from clio_agent.plugin_host._fence import NotFencedError, PluginFence  # noqa: PLC0415
        from clio_agent.plugins.source import PluginSource  # noqa: PLC0415

        scope = host.scope
        assert scope.root is not None
        fence = PluginFence(scope)
        stated = {
            "id": scope.plugin,
            "root": str(scope.root),
            "python": str(PluginSource.at(scope.root).python_root),
            "near": ",".join(dict.fromkeys(name for name, _port in fence.near())),
        }
        try:
            owned, confined = fence.start(
                environment.command(MAIN, json.dumps(stated)),
                folder=folder,
                env={MARK: mark(), "PYTHONUTF8": "1"},
                writes=writes,
                environment=environment.root,
                reads=(environment.authoring,),
                npm=npm,
            )
        except (NotFencedError, OSError) as exc:
            raise WorkerUnavailable(
                WorkerProblem.plugin_worker_not_started,
                f"the process of {scope.plugin} was not started: {exc}",
            ) from exc
        trace.event(
            "PLUGIN-WORKER",
            "started plugin=%s session=%s pid=%s mechanism=%s reads_enforced=%s",
            *(scope.plugin, scope.session_id, owned.process.pid),
            *(confined.result.mechanism, confined.reads_enforced),
        )
        return cls(owned, plugin=scope.plugin, root=scope.root)

    # ---- its state ------------------------------------------------------------------

    @property
    def pid(self) -> int:
        """The process that was started: of the fence, where there is one."""

        return self._process.pid

    @property
    def alive(self) -> bool:
        """It can take a call."""

        return not self._over.is_set() and not self._why and self._process.poll() is None

    @property
    def busy(self) -> bool:
        """A call runs, or what one began."""

        with self._lock:
            calls = list(self._calls.values())
        return any(not call.answer.done() or call.goes_on for call in calls)

    def until_ready(self, timeout: float, stopped: threading.Event | None = None) -> None:
        """Wait until it takes calls.

        Raises:
            WorkerUnavailable: It ended first, or is not ready after ``timeout`` seconds. It is
                then ended.
        """

        deadline = time.monotonic() + timeout
        while True:
            try:
                self._ready.result(0.1)
                return
            except concurrent.futures.TimeoutError:
                if time.monotonic() < deadline and not (stopped and stopped.is_set()):
                    continue
            except WorkerUnavailable as gone:
                raise WorkerUnavailable(
                    WorkerProblem.plugin_worker_not_started, str(gone), where=gone.where
                ) from gone
            self.end("not_ready")
            raise WorkerUnavailable(
                WorkerProblem.plugin_worker_not_started,
                f"the process of {self.plugin} was not ready after {timeout:g} seconds. "
                f"{self._last_words()}".strip(),
            )

    # ---- calls ----------------------------------------------------------------------

    def call(
        self,
        host: ServerHost,
        part: PartKind,
        name: str,
        arguments: Mapping[str, Any],
        *,
        module: str,
        attr: str,
    ) -> Serving:
        """Begin a call. Its ``answer`` raises :class:`PartFailed` or :class:`WorkerUnavailable`.

        What the code asks of ``host`` runs in the context this was called in.

        Raises:
            WireError: The arguments are not data.
        """

        serving = Serving(uuid4().hex, name, host, contextvars.copy_context())
        scope = host.scope
        message = Call(
            serving.id,
            part,
            name,
            dict(arguments),
            module=module,
            attr=attr,
            conversation=scope.session_id,
            turn=scope.turn,
            call=scope.call,
        )
        line = encode(message)
        with self._lock:
            self._calls = {
                key: call
                for key, call in self._calls.items()
                if not call.answer.done() or call.goes_on
            }
            self._calls[serving.id] = serving
        self.last_used = time.monotonic()
        try:
            self._send(line)
        except (OSError, ValueError):  # it ended just now; reading its end may be over already
            self._over.wait(GRACE_S)
            self._fail(serving, self._gone(serving))
        return serving

    def cancel(self, serving: Serving) -> None:
        """Stop a call. If it does not end soon, the process does."""

        with contextlib.suppress(OSError, ValueError):
            self._send(encode(Cancel(serving.id)))

        def overdue() -> None:
            if not serving.answer.done():
                why = f"{serving.name} was stopped and did not end"
                threading.Thread(target=self.end, args=(why,), daemon=True).start()

        loop = _service()
        loop.call_soon_threadsafe(loop.call_later, GRACE_S, overdue)

    def _send(self, line: str) -> None:
        assert self._process.stdin is not None
        with self._sending:
            self._process.stdin.write(line.encode("utf-8") + b"\n")
            self._process.stdin.flush()

    # ---- what it says ---------------------------------------------------------------

    def _read(self, errors: threading.Thread) -> None:
        out = self._process.stdout
        assert out is not None
        try:
            while line := out.readline(MAX_LINE):
                self._take(decode(line))
        except WireError as exc:
            self._why = self._why or f"it sent what is no message: {exc}"[:500]
        except (OSError, ValueError):
            pass  # its pipe was closed: it is being ended
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._process.wait(GRACE_S / 4)  # its own exit code says more than a kill's
        self._owned.end()  # nothing it started outlives it
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._process.wait(GRACE_S)
        errors.join(GRACE_S)
        self._settle()

    def _drain(self) -> None:
        assert self._process.stderr is not None
        with contextlib.suppress(OSError, ValueError):
            for line in self._process.stderr:
                self._said.append(line.decode("utf-8", "replace").rstrip()[:2000])

    def _take(self, message: WorkerMessage) -> None:
        if isinstance(message, HostCall):
            self._serve(message)
        elif isinstance(message, Cancel):
            with self._lock:
                asks = [call.asks.get(message.id) for call in self._calls.values()]
            for ask in asks:
                if ask is not None:
                    ask.cancel()
        elif isinstance(message, Result | Error):
            if message.id == READY and not self._ready.done():
                self._ready.set_result(None)
                return
            with self._lock:
                serving = self._calls.get(message.id)
            if serving is None or serving.answer.done():
                return
            self.last_used = time.monotonic()
            if isinstance(message, Result):
                serving.answer.set_result(message.value)
            else:
                serving.answer.set_exception(PartFailed(message))

    def _serve(self, message: HostCall) -> None:
        """Answer one use of the host, in the context of the call it belongs to."""

        from clio_agent.plugin_host import serve_host_call  # noqa: PLC0415

        with self._lock:
            serving = self._calls.get(message.during)

        async def answer() -> None:
            said: Result | Error
            if serving is None or (serving.answer.done() and not serving.goes_on):
                said = Error(
                    message.id, ErrorReason.unknown, "the call this host was given for is over"
                )
            else:
                said = await serve_host_call(serving.host, message)
            try:
                line = encode(said)
            except WireError as exc:
                line = encode(Error(message.id, ErrorReason.not_data, str(exc)))
            with contextlib.suppress(OSError, ValueError):  # it ended meanwhile
                await asyncio.to_thread(self._send, line)

        context = serving.context.copy() if serving is not None else contextvars.Context()
        sent = context.run(asyncio.run_coroutine_threadsafe, answer(), _service())
        if serving is not None:
            serving.asks[message.id] = sent
            sent.add_done_callback(lambda _done: serving.asks.pop(message.id, None))

    # ---- its end --------------------------------------------------------------------

    def end(self, why: str) -> None:
        """End the process and everything it started. ``why`` is for the trace, and for the
        calls that still ran."""

        self._why = self._why or why
        self._owned.end()
        self._over.wait(GRACE_S)

    def _settle(self) -> None:
        self._over.set()
        with self._lock:
            calls, self._calls = list(self._calls.values()), {}
        if not self._ready.done():
            self._ready.set_exception(self._gone(None))
        for serving in calls:
            for ask in list(serving.asks.values()):
                ask.cancel()
            for work in list(serving.host.work.values()):
                work.cancel()
            if not serving.answer.done():
                self._fail(serving, self._gone(serving))
        for stream in (self._process.stdin, self._process.stdout, self._process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        trace.event(
            "PLUGIN-WORKER",
            "ended plugin=%s pid=%s exit=%s reason=%s",
            *(self.plugin, self.pid, self._process.returncode, self._why or "it_ended"),
        )

    @staticmethod
    def _fail(serving: Serving, problem: Exception) -> None:
        with contextlib.suppress(concurrent.futures.InvalidStateError):
            serving.answer.set_exception(problem)

    def _gone(self, serving: Serving | None) -> WorkerUnavailable:
        doing = f" while {serving.name} ran" if serving is not None else ""
        why = self._why or f"exit code {self._process.returncode}"
        return WorkerUnavailable(
            WorkerProblem.plugin_worker_died,
            f"the process of {self.plugin} ended{doing}: {why}. {self._last_words()}".strip(),
            where=self._last_line(),
        )

    def _last_line(self) -> str:
        """The plugin's own line in what a crash in a package wrote."""

        found = next((line for line in self._said if str(self.root) in line), "")
        return found.strip().replace(f"{self.root}{os.sep}", "")

    def _last_words(self) -> str:
        from clio_agent.runtime.sandbox_diagnosis import fence_start_failure  # noqa: PLC0415

        if failed := fence_start_failure("\n".join(self._said)):
            return failed
        said = [line for line in self._said if line.strip()][-5:]
        return f"It last wrote: {' | '.join(said)}"[:1000] if said else ""


def mark() -> str:
    """What marks the processes of this server: its process and when that began."""

    from clio_agent.arc.pid_identity import proc_create_time  # noqa: PLC0415

    return f"{os.getpid()}:{proc_create_time(os.getpid())}"


__all__ = [
    "GRACE_S",
    "MAIN",
    "MARK",
    "PartFailed",
    "PluginWorker",
    "Serving",
    "WorkerProblem",
    "WorkerUnavailable",
    "mark",
]
