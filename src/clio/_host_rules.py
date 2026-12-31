"""What ``FakeHost`` and the server's host decide the same way: what a caller may use, how a
path reads a value, which answer means yes, and how a program's output is kept."""

from __future__ import annotations

import asyncio
import contextlib
import json
import subprocess
import threading
from collections import deque
from collections.abc import Callable, Collection, Mapping, Sequence
from enum import StrEnum
from typing import Any, cast

from clio.host import (
    FREE_FOR_DATA,
    READ_ONLY,
    Artifacts,
    Calls,
    Capability,
    CapabilityNotGranted,
    Context,
    HostError,
    HostReason,
    Models,
    OpenFile,
    Paths,
    Processes,
    ProcessResult,
    Questions,
    Records,
    Session,
    Settings,
    Tasks,
    Tools,
    Web,
)


def check_table(name: str, rows: Any) -> None:
    """Raise unless ``rows`` can be a table in a file with this name."""

    if not name.lower().endswith((".parquet", ".csv")):
        raise HostError(HostReason.invalid, f"{name}: a table is a .parquet or a .csv file")
    if not rows or not all(isinstance(row, Mapping) and row for row in rows):
        raise HostError(HostReason.invalid, f"{name}: give one mapping or more, one for each row")


class HostAccess(StrEnum):
    """What kind of code a host is for."""

    #: A tool, a hook or a command: every method of the capabilities it was given.
    full = "full"
    #: A tool marked read-only: those of them that change nothing.
    read_only = "read_only"
    #: A page's data function: the methods of :data:`clio.host.READ_ONLY`, and beside
    #: :data:`clio.host.FREE_FOR_DATA` only of the capabilities it was given.
    data = "data"


#: The methods that change something, which a read-only tool may not call. A program or a tool
#: it starts is held to the same by its fence and by the permissions.
CHANGES: Mapping[Capability, frozenset[str]] = {
    Capability.context: frozenset({"retire", "replace", "compact"}),
    Capability.records: frozenset({"append", "append_all"}),
    Capability.artifacts: frozenset({"register", "create", "create_table", "transform"}),
    Capability.tasks: frozenset({"background", "start_subagent", "progress", "cancel"}),
}


def granted(
    plugin: str, capabilities: Collection[Capability], access: HostAccess, capability: Capability
) -> None:
    """Raise unless a host of ``plugin`` offers ``capability``.

    Raises:
        CapabilityNotGranted: The plugin does not list it.
        HostError: ``read_only`` for one a data function never has.
    """

    if access is HostAccess.data:
        if capability not in READ_ONLY:
            raise HostError(
                HostReason.read_only,
                f"a data function reads and changes nothing: it has no host.{capability}",
            )
        if capability not in FREE_FOR_DATA and capability not in capabilities:
            raise CapabilityNotGranted(capability, plugin)
    elif capability not in capabilities:
        raise CapabilityNotGranted(capability, plugin)


def allowed(access: HostAccess, capability: Capability, method: str) -> None:
    """Raise ``read_only`` unless code of this ``access`` may use ``method``."""

    if access is HostAccess.data and method not in READ_ONLY.get(capability, ()):
        raise HostError(
            HostReason.read_only,
            f"a data function reads and changes nothing: host.{capability}.{method} is not for it",
        )
    if access is HostAccess.read_only and method in CHANGES.get(capability, ()):
        raise HostError(
            HostReason.read_only,
            f"host.{capability}.{method} changes something, and this tool is marked read-only",
        )


def web_method(access: HostAccess, method: str) -> str:
    """``method`` of a request, in capitals, where nobody allowed code that only reads another.

    Raises:
        HostError: ``method_not_allowed`` when code of this ``access`` may only read.
    """

    method = method.upper()
    if access is not HostAccess.full and method not in ("GET", "HEAD"):
        who = "a data function" if access is HostAccess.data else "a tool marked read-only"
        raise HostError(HostReason.method_not_allowed, f"{who} sends GET and HEAD, not {method}")
    return method


class _Guarded:
    """One capability with the methods its caller may not use refused."""

    def __init__(self, part: Any, access: HostAccess, capability: Capability) -> None:
        self._part, self._access, self._capability = part, access, capability

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._part, name)
        try:
            allowed(self._access, self._capability, name)
        except HostError as refusal:
            if not callable(found):
                raise
            why = refusal

            async def refuse(*_args: Any, **_kwargs: Any) -> Any:
                raise why

            return refuse
        return found


class GuardedHost:
    """The attributes of a ``PluginHost``, each only when it was granted.

    A subclass makes the parts: :meth:`part` is asked once for each.
    """

    def __init__(
        self, plugin: str, capabilities: Collection[Capability], access: HostAccess
    ) -> None:
        self.plugin = plugin
        self.capabilities = frozenset(capabilities)
        self.access = access
        self._parts: dict[Capability, Any] = {}

    def part(self, capability: Capability) -> Any:
        """The object behind ``host.<capability>``."""

        raise NotImplementedError

    def use(self, capability: Capability) -> Any:
        """``host.<capability>``, or the reason it is not there."""

        granted(self.plugin, self.capabilities, self.access, capability)
        found = self._parts.get(capability)
        if found is None:
            found = self.part(capability)
            if self.access is not HostAccess.full:
                found = _Guarded(found, self.access, capability)
            self._parts[capability] = found
        return found

    @property
    def session(self) -> Session:
        return cast(Session, self.use(Capability.session))

    @property
    def context(self) -> Context:
        return cast(Context, self.use(Capability.context))

    @property
    def records(self) -> Records:
        return cast(Records, self.use(Capability.records))

    @property
    def calls(self) -> Calls:
        return cast(Calls, self.use(Capability.calls))

    @property
    def tools(self) -> Tools:
        return cast(Tools, self.use(Capability.tools))

    @property
    def processes(self) -> Processes:
        return cast(Processes, self.use(Capability.processes))

    @property
    def questions(self) -> Questions:
        return cast(Questions, self.use(Capability.questions))

    @property
    def models(self) -> Models:
        return cast(Models, self.use(Capability.models))

    @property
    def artifacts(self) -> Artifacts:
        return cast(Artifacts, self.use(Capability.artifacts))

    @property
    def tasks(self) -> Tasks:
        return cast(Tasks, self.use(Capability.tasks))

    @property
    def settings(self) -> Settings:
        return cast(Settings, self.use(Capability.settings))

    @property
    def paths(self) -> Paths:
        return cast(Paths, self.use(Capability.paths))

    @property
    def web(self) -> Web:
        return cast(Web, self.use(Capability.web))

    @property
    def file(self) -> OpenFile:
        return cast(OpenFile, self.use(Capability.file))


# ---- values ---------------------------------------------------------------------------


def path_names(path: str) -> list[str]:
    """The names of a path: ``a.b.0.c``, ``/a/b/0/c`` and ``a.b[0].c`` are the same.

    Raises:
        HostError: ``invalid`` for a path with no name in it.
    """

    plain = path.replace("[", ".").replace("]", "").replace("/", ".")
    names = [name for name in plain.split(".") if name]
    if not names:
        raise HostError(HostReason.invalid, "path names a value in the result: 'readings.0.value'")
    return names


def step_into(value: Any, name: str, *, path: str, ref: str) -> Any:
    """The value under one name of a path. Text that is JSON is read as what it holds.

    Raises:
        HostError: ``field_unknown``, with the names there are.
    """

    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = None
        if not isinstance(value, Mapping | list):
            raise HostError(
                HostReason.field_unknown, f"{ref} gave plain text there, so it has no {path!r}"
            )
    if isinstance(value, Mapping):
        if name in value:
            return value[name]
        there = ", ".join(sorted(str(key) for key in value if not str(key).startswith("_"))[:24])
        raise HostError(
            HostReason.field_unknown,
            f"{ref} has no {path!r}: at {name!r} there is {there or 'nothing'}",
        )
    if isinstance(value, list | tuple):
        if name.isdecimal() and int(name) < len(value):
            return value[int(name)]
        raise HostError(
            HostReason.field_unknown,
            f"{ref} has no {path!r}: there are {len(value)} items where it names {name!r}",
        )
    raise HostError(
        HostReason.field_unknown,
        f"{ref} has no {path!r}: a {type(value).__name__} is where it names {name!r}",
    )


def yes_options(options: Sequence[str], approves: Sequence[str]) -> tuple[str, ...]:
    """The options that mean yes. Without options they are Yes and No.

    Raises:
        HostError: ``invalid`` when ``approves`` names an option there is not.
    """

    offered = tuple(options) or ("Yes", "No")
    if unknown := [item for item in approves if item not in offered]:
        raise HostError(
            HostReason.invalid, f"approves names {unknown}, which options does not have"
        )
    return tuple(approves) if options else (tuple(approves) or ("Yes",))


# ---- programs -------------------------------------------------------------------------

#: The most of a program's output that is kept: the end of it.
KEPT_OUTPUT = 4 * 1024 * 1024


class _Tail:
    """The end of a stream, as bytes."""

    def __init__(self) -> None:
        self.parts: deque[bytes] = deque()
        self.size = 0
        self.cut = False

    def add(self, data: bytes) -> None:
        self.parts.append(data)
        self.size += len(data)
        while self.size > KEPT_OUTPUT and len(self.parts) > 1:
            self.size -= len(self.parts.popleft())
            self.cut = True

    @property
    def text(self) -> str:
        return b"".join(self.parts).decode("utf-8", "replace")


class ProgramRun:
    """A started program: ``clio.host.RunningProcess`` over a ``Popen`` with binary pipes.

    It can be awaited from any event loop.
    """

    def __init__(self, process: subprocess.Popen[bytes], stop: Callable[[], None]) -> None:
        self._process, self._stop = process, stop
        self._out, self._err = _Tail(), _Tail()
        self._lines: deque[str] = deque()
        self._lock = threading.Lock()
        self._waiting: list[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]] = []
        self._read_to_end = self._errors_read = False
        self._ended = False
        for target in (self._read_out, self._read_err):
            threading.Thread(target=target, name="clio-plugin-program", daemon=True).start()
        threading.Thread(target=self._await_end, name="clio-plugin-program", daemon=True).start()

    @property
    def pid(self) -> int:
        """:attr:`clio.host.RunningProcess.pid`."""

        return self._process.pid

    @property
    def ended(self) -> bool:
        """It is over, and what it wrote was read."""

        return self._ended

    async def write(self, text: str) -> None:
        """:meth:`clio.host.RunningProcess.write`."""

        try:
            await asyncio.to_thread(self._write, text)
        except (OSError, ValueError) as exc:
            raise HostError(HostReason.invalid, "the program takes no more input") from exc

    def _write(self, text: str) -> None:
        assert self._process.stdin is not None
        self._process.stdin.write(text.encode())
        self._process.stdin.flush()

    def feed(self, text: str) -> None:
        """Give all of its input beside what it does, and tell it that nothing more comes."""

        threading.Thread(
            target=self._feed, args=(text,), name="clio-plugin-program", daemon=True
        ).start()

    def _feed(self, text: str) -> None:
        assert self._process.stdin is not None
        with contextlib.suppress(OSError, ValueError):  # it ended without reading all of it
            self._process.stdin.write(text.encode())
        with contextlib.suppress(OSError):
            self._process.stdin.close()

    async def read_line(self) -> str:
        """:meth:`clio.host.RunningProcess.read_line`."""

        await self._until(lambda: bool(self._lines) or self._read_to_end)
        with self._lock:
            return self._lines.popleft() if self._lines else ""

    async def wait(self, timeout: float | None = None) -> ProcessResult:
        """:meth:`clio.host.RunningProcess.wait`."""

        try:
            await asyncio.wait_for(self._until(lambda: self._ended), timeout)
        except TimeoutError as exc:
            raise HostError(
                HostReason.process_timed_out, f"the program still ran after {timeout:g} seconds"
            ) from exc
        return ProcessResult(
            exit_code=int(self._process.returncode or 0),
            stdout=self._out.text,
            stderr=self._err.text,
            truncated=self._out.cut or self._err.cut,
        )

    async def stop(self) -> None:
        """:meth:`clio.host.RunningProcess.stop`."""

        await asyncio.to_thread(self._stop)
        await self._until(lambda: self._ended)

    def _read_out(self) -> None:
        assert self._process.stdout is not None
        for line in self._process.stdout:
            with self._lock:
                self._out.add(line)
                self._lines.append(line.decode("utf-8", "replace").rstrip("\r\n"))
            self._tell()
        self._read_to_end = True
        self._tell()

    def _read_err(self) -> None:
        assert self._process.stderr is not None
        for line in self._process.stderr:
            with self._lock:
                self._err.add(line)
        self._errors_read = True

    def _await_end(self) -> None:
        self._process.wait()
        # What it wrote last is read before anyone is told that it ended. A child it left
        # behind can hold the pipe open: then the output so far is what there is.
        for _ in range(50):
            if self._read_to_end and self._errors_read:
                break
            threading.Event().wait(0.02)
        self._stop()
        self._ended = self._read_to_end = True
        self._tell()

    def _tell(self) -> None:
        with self._lock:
            waiting, self._waiting = self._waiting, []
        for loop, future in waiting:
            try:
                loop.call_soon_threadsafe(_settle, future)
            except RuntimeError:  # that loop closed: nobody waits there now
                continue

    async def _until(self, ready: Callable[[], bool]) -> None:
        while not ready():
            loop = asyncio.get_running_loop()
            future: asyncio.Future[None] = loop.create_future()
            with self._lock:
                self._waiting.append((loop, future))
            if ready():
                return
            await future


def _settle(future: asyncio.Future[None]) -> None:
    if not future.done():
        future.set_result(None)


def check_argv(argv: Sequence[str]) -> list[str]:
    """``argv`` as a list of text with a program first.

    Raises:
        HostError: ``invalid`` when it is none.
    """

    if isinstance(argv, str) or not argv or not all(isinstance(item, str) for item in argv):
        raise HostError(
            HostReason.invalid, "argv is the program and its arguments as a list: ['git', 'log']"
        )
    return list(argv)


def not_started(argv: Sequence[str], why: object) -> HostError:
    """The error of a program that could not be started."""

    return HostError(HostReason.process_not_started, f"{argv[0]} was not started: {why}")


__all__ = [
    "CHANGES",
    "GuardedHost",
    "HostAccess",
    "ProgramRun",
    "allowed",
    "check_argv",
    "granted",
    "not_started",
    "path_names",
    "step_into",
    "yes_options",
]
