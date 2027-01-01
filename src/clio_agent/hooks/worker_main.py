"""A plugin's own process: it imports the plugin's code and runs what the server asks for.

The server (:mod:`clio_agent.hooks._worker`) starts it in the plugin's environment, inside a
fence, and the two talk in :mod:`~clio_agent.hooks._worker_messages`. The code run here has the
standard library, the plugin's packages, the part of ``clio`` a plugin is written with, and the
plugin's own files. Nothing of the server can be imported: what this module needs of it is
loaded first and then taken away (:class:`_ServerImports`). ``clio_agent.sdk`` is no part of the
server: it is the earlier name of ``clio``, which plugins of older releases import.

An ``async`` function runs on the one event loop of this process, so calls of a plugin run
beside each other and can share a client; any other function gets a thread of its own. What the
plugin prints goes to the server's diagnostics and never mixes with the messages.

The process ends when its standard input does: that is how it learns that the server is gone.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import faulthandler
import importlib.util
import inspect
import json
import linecache
import os
import signal
import sys
import threading
import traceback
import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib.abc import MetaPathFinder
from pathlib import Path
from typing import Any

_SERVER = "clio_agent"
#: The name ``clio`` had before (:mod:`clio_agent.sdk`).
_EARLIER = f"{_SERVER}.sdk"
_HERE = Path(__file__).resolve().parents[1]


if os.environ.get("CLIO_CONTAINER"):  # before anything here makes a pipe or a folder
    _place = _HERE / "runtime" / "_container_site" / "sitecustomize.py"
    _found = importlib.util.spec_from_file_location("_clio_container", _place)
    assert _found is not None and _found.loader is not None
    _found.loader.exec_module(importlib.util.module_from_spec(_found))


class NotForPluginsError(ImportError):
    """The code of a plugin imported a part of CLIO that only the server or a script has."""


class _ServerImports(MetaPathFinder):
    """Refuses every import of the server's own code; :data:`_EARLIER` is ``clio``'s."""

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> None:
        del path, target
        if fullname == _EARLIER or fullname.startswith(f"{_EARLIER}."):
            return
        if fullname == _SERVER or fullname.startswith(f"{_SERVER}."):
            raise NotForPluginsError(
                f"`{fullname}` is not available to a plugin's code; use PluginHost.", name=fullname
            )


def _bare_package(name: str) -> None:
    """Put the server's package ``name`` in place without running its ``__init__``."""

    package = types.ModuleType(name)
    package.__path__ = [str(_HERE.joinpath(*name.split(".")[1:]))]
    sys.modules[name] = package


def _load_ours() -> types.SimpleNamespace:
    """The modules of the server this process shares, loaded without their packages."""

    for name in (_SERVER, *(f"{_SERVER}.{part}" for part in ("hooks", "plugin_host", "plugins"))):
        _bare_package(name)
    from clio_agent.hooks import _actions, _events, _worker_messages  # noqa: PLC0415
    from clio_agent.plugin_host import _wire, remote  # noqa: PLC0415
    from clio_agent.plugins import _importing  # noqa: PLC0415

    ours = types.SimpleNamespace(
        actions=_actions,
        events=_events,
        messages=_worker_messages,
        wire=_wire,
        remote=remote,
        importing=_importing,
    )
    for name in [name for name in sys.modules if name.partition(".")[0] == _SERVER]:
        del sys.modules[name]
    _bare_package(_SERVER)  # empty: only the earlier name of ``clio`` can be imported from it
    sys.meta_path.insert(0, _ServerImports())
    return ours


@dataclass(frozen=True)
class _Plugin:
    """The plugin this process is for."""

    id: str
    #: What is installed.
    root: Path
    #: The folder its Python is in.
    python: Path


class _Running:
    """One call that runs, and how to stop it."""

    def __init__(self) -> None:
        self.task: asyncio.Task[None] | None = None
        #: It runs on a thread, which cannot be ended: the server ends the process instead.
        self.on_thread = False
        self.cancelled = False


class PluginProcess:
    """Runs the calls the server sends, and carries what the code asks CLIO for."""

    def __init__(self, plugin: _Plugin, ours: types.SimpleNamespace, out: Any) -> None:
        self._plugin, self._ours, self._out = plugin, ours, out
        self._sending = threading.Lock()
        self._running: dict[str, _Running] = {}
        #: What the plugin's code waits for from the server, by the id of its message.
        self._asked: dict[str, concurrent.futures.Future[Any]] = {}
        self._loop = asyncio.new_event_loop()

    # ---- messages -------------------------------------------------------------------

    def send(self, message: Any) -> None:
        """Send one message to the server."""

        messages = self._ours.messages
        line = (messages.encode(message) + "\n").encode("utf-8")
        if len(line) > messages.MAX_LINE:
            size, most = len(line) // 2**20, messages.MAX_LINE // 2**20
            raise messages.TooLargeError(
                f"it is {size} MB as a message, and one holds {most} MB. Return a part of it"
            )
        with self._sending:
            self._out.write(line)
            self._out.flush()

    def read(self, lines: Any) -> None:
        """Take the server's messages until there are no more. Not on the event loop."""

        messages = self._ours.messages
        for line in lines:
            message = messages.decode(line)
            if isinstance(message, messages.Call | messages.Cancel):
                self._loop.call_soon_threadsafe(self._take, message)
                continue
            waiting = self._asked.pop(message.id, None)
            if waiting is not None and waiting.set_running_or_notify_cancel():
                waiting.set_result(message)

    def _take(self, message: Any) -> None:
        if isinstance(message, self._ours.messages.Call):
            running = self._running[message.id] = _Running()
            running.task = self._loop.create_task(self._serve(message, running))
        elif (found := self._running.get(message.id)) is not None:
            found.cancelled = True
            if not found.on_thread and found.task is not None:
                found.task.cancel()

    async def ask(self, message: Any) -> Any:
        """Send a use of the host, and wait for its answer. Usable from any event loop."""

        answer: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._asked[message.id] = answer
        try:
            self.send(message)
            return await asyncio.wrap_future(answer)
        except asyncio.CancelledError:
            self.send(self._ours.messages.Cancel(message.id))
            raise
        finally:
            self._asked.pop(message.id, None)

    def run(self) -> None:
        """Serve calls until the process ends."""

        self.send(self._ours.messages.Result(self._ours.messages.READY, {"pid": os.getpid()}))
        self._loop.run_forever()

    # ---- one call -------------------------------------------------------------------

    async def _serve(self, call: Any, running: _Running) -> None:
        messages = self._ours.messages
        reasons = messages.ErrorReason
        from clio.host import HostError  # noqa: PLC0415 - its module path is set by now

        try:
            answer = messages.Result(call.id, await self._value(call, running))
        except asyncio.CancelledError:
            answer = messages.Error(call.id, reasons.cancelled)
        except (messages.WireError, self._ours.actions.NotAnAction) as exc:
            answer = messages.Error(call.id, reasons.not_data, str(exc))
        except BaseException as exc:  # noqa: BLE001 - told to the server, which goes on
            reason, code = reasons.raised, type(exc).__name__
            if isinstance(exc, PermissionError):
                reason = reasons.denied
            elif isinstance(exc, HostError):
                reason, code = reasons.host, str(exc.reason)
            answer = messages.Error(call.id, reason, str(exc), code, self._where(exc))
        if running.cancelled:
            answer = messages.Error(call.id, reasons.cancelled)
        self._running.pop(call.id, None)
        try:
            self.send(answer)
        except messages.TooLargeError as exc:
            self.send(messages.Error(call.id, reasons.too_large, str(exc)))
        except messages.WireError as exc:
            self.send(messages.Error(call.id, reasons.not_data, str(exc)))

    async def _value(self, call: Any, running: _Running) -> Any:
        kinds = self._ours.messages.PartKind
        # An import may take long, and a plugin's other calls go on meanwhile.
        found = await self._on_thread(lambda: self._part(call.module, call.attr), running)
        if call.part == kinds.schema:
            from clio.tool_schema import input_schema  # noqa: PLC0415

            timeout = getattr(found, "timeout", None)
            return {"schema": input_schema(found.function), "timeout": timeout}
        given: tuple[Any, ...] = ()
        named: dict[str, Any] = {}
        function = getattr(found, "function", found)
        if call.part == kinds.tool:
            from clio.tool_schema import arguments  # noqa: PLC0415

            named = arguments(function, call.arguments)
        elif call.part == kinds.hook:
            given = (self._ours.events.event_from_json(call.arguments["event"]),)
        elif call.part == kinds.command:
            given = (str(call.arguments["args"]),)
        else:
            given = (call.arguments["request"],)
        from clio.host import host_parameter  # noqa: PLC0415

        if name := host_parameter(function):
            named[name] = await self._ours.remote.RemoteHost.connect(
                self._plugin.id, call.id, self.ask
            )
        if inspect.iscoroutinefunction(function):
            value = await function(*given, **named)
        else:
            value = await self._on_thread(lambda: function(*given, **named), running)
        if call.part == kinds.data and name:
            await named[name].tell_used()
        return self._as_data(call, given, value)

    def _as_data(self, call: Any, given: tuple[Any, ...], value: Any) -> Any:
        kinds = self._ours.messages.PartKind
        if call.part == kinds.hook:
            (event,) = given
            actions = self._ours.actions
            return actions.actions_to_json(event, actions.read_returned(event, value))
        if call.part == kinds.command:
            from clio.commands import CommandDraft, CommandNote, CommandPrompt  # noqa: PLC0415

            if value is None:
                return None
            answers = {CommandNote: "note", CommandDraft: "draft", CommandPrompt: "prompt"}
            if isinstance(value, CommandNote | CommandDraft | CommandPrompt):
                return {answers[type(value)]: value.text}
            raise self._ours.messages.WireError(
                f"{call.name} returned {type(value).__name__}; a command returns command.note, "
                "command.draft, command.prompt or nothing"
            )
        try:
            if call.part == kinds.data:
                from clio.views import ViewBytes  # noqa: PLC0415

                part = isinstance(value, ViewBytes)
                return {"part" if part else "value": self._ours.wire.to_data(value)}
            return self._ours.wire.to_data(value)
        except ValueError as exc:
            raise self._ours.messages.WireError(
                f"what {call.name} returned is not plain data: {exc}"
            ) from exc

    async def _on_thread(self, work: Callable[[], Any], running: _Running) -> Any:
        """What ``work`` gives, on a thread of its own."""

        done: concurrent.futures.Future[Any] = concurrent.futures.Future()
        context = contextvars.copy_context()

        def run() -> None:
            try:
                value = context.run(work)
            except BaseException as exc:  # noqa: BLE001 - raised again where it is waited for
                # A future cannot raise StopIteration, and its like would end the loop.
                done.set_exception(exc if isinstance(exc, Exception) else _Ended(exc))
            else:
                done.set_result(value)

        running.on_thread = True
        threading.Thread(target=run, name="clio-plugin-call", daemon=True).start()
        try:
            value = await asyncio.wrap_future(done)
        except _Ended as ended:
            raise RuntimeError(f"{type(ended.by).__name__}: {ended.by}") from ended.by
        finally:
            running.on_thread = False
        if running.cancelled:
            raise asyncio.CancelledError
        return value

    def _part(self, module: str, attr: str) -> Any:
        parts = Path(module).with_suffix("").parts
        loaded = self._ours.importing.import_under(self._plugin.python, parts)
        try:
            return getattr(loaded, attr)
        except AttributeError:
            raise AttributeError(f"`{attr}` is not in {module} once the file has run") from None

    def _where(self, exc: BaseException) -> str:
        """The plugin's own last line that ``exc`` came through, for its author."""

        seen: BaseException | None = exc
        while seen is not None:
            if at := self._ours.importing.raised_at(self._plugin.root, seen):
                file, line = at
                base = self._plugin.python if file.is_relative_to(self._plugin.python) else file
                shown = file.relative_to(base).as_posix() if base != file else file.name
                code = linecache.getline(str(file), line).strip()
                return f"{shown}:{line}" + (f": {code}" if code else "")
            seen = seen.__cause__ or seen.__context__
        return ""


class _Ended(Exception):
    """What a function raised that is no ``Exception``, such as ``SystemExit``."""

    def __init__(self, by: BaseException) -> None:
        super().__init__(str(by))
        self.by = by


def _leave() -> None:
    """End this process and what it started: nobody reads its answers any more."""

    if hasattr(os, "killpg") and os.getpgrp() == os.getpid():
        os.killpg(0, signal.SIGKILL)
    os._exit(0)


def _nearby(hosts: str) -> None:
    """Have clients go straight to the services the plugin may reach on this computer and its
    network. Where the fence has a network of its own they are at their address inside it, and
    its proxy knows hosts of the internet only."""

    if hosts and os.environ.get("CLIO_EGRESS_RELAY"):
        for name in ("NO_PROXY", "no_proxy"):
            os.environ[name] = ",".join(filter(None, (os.environ.get(name, ""), hosts)))


def main(arguments: Sequence[str]) -> None:
    """Run the plugin that the JSON in ``arguments`` names, until standard input ends."""

    stated: Mapping[str, str] = json.loads(arguments[0])
    out = os.fdopen(os.dup(1), "wb")
    lines = os.fdopen(os.dup(0), "rb")
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)  # also resets the process's standard input handle on Windows
    os.close(null)
    os.dup2(2, 1)
    _nearby(stated.get("near", ""))
    faulthandler.enable(file=2)  # a crash in a package says which line of the plugin it was
    plugin = _Plugin(stated["id"], Path(stated["root"]), Path(stated["python"]))
    process = PluginProcess(plugin, _load_ours(), out)

    def read() -> None:
        try:
            process.read(lines)
        except BaseException:  # noqa: BLE001 - without the server's messages it can do nothing
            traceback.print_exc()
        _leave()

    threading.Thread(target=read, name="clio-server-messages", daemon=True).start()
    process.run()


if __name__ == "__main__":
    main(sys.argv[1:])
