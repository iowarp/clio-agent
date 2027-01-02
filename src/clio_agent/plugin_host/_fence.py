"""The fence around a plugin's processes: its worker, and the programs its code starts.

What each may write, read and reach follows from the run of the plugin's code it is for
(:class:`~clio_agent.plugin_host._scope.HostScope`):

* it writes what a shell command of the conversation may, and the plugin's own two folders;
  for a tool marked read-only and for a data function, the plugin's scratch folder alone, with
  its cache and temporary folder in it;
* it reads anything but CLIO's folders, the stored sign-ins and the person's keys
  (:mod:`clio_agent.runtime.read_profiles`);
* it reaches the hosts its plugin declared and the person approved. A host nobody declared is
  asked about when it is tried, as for a page of the plugin;
* its environment names no credential.
"""

from __future__ import annotations

import contextvars
import logging
import subprocess
import threading
import weakref
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio._host_rules import HostAccess
from clio.host import HostError, HostReason
from clio_agent.plugin_host._scope import HostScope
from clio_agent.plugin_host.paths import scratch_of

if TYPE_CHECKING:
    from clio_agent.plugins.npm_programs import NpmForPrograms

logger = logging.getLogger(__name__)

#: The programs that run now, by conversation, to end them with it.
_RUNNING: dict[str, weakref.WeakSet[Any]] = {}
_RUNNING_LOCK = threading.Lock()


class NotFencedError(Exception):
    """A plugin's process was not started: its sandbox could not be set up."""


class FencedProcess:
    """A process of a plugin, and what it holds of the server until it ends."""

    def __init__(
        self, process: subprocess.Popen[bytes], confined: Any, ended: threading.Event
    ) -> None:
        from clio_agent.runtime.task_process_tree import TaskProcessTree  # noqa: PLC0415

        self.process, self._confined = process, confined
        #: Set once it ends: what the person is asked about its connections is taken away.
        self._ended = ended
        self._lock = threading.Lock()
        self._tree: Any = TaskProcessTree(process.pid)

    def end(self) -> None:
        """Stop it and what it started, and give back its network channel. Once."""

        with self._lock:
            tree, self._tree = self._tree, None
        if tree is None:
            return
        self._ended.set()
        try:
            tree.terminate()
        finally:
            tree.close()
            _release(self._confined)


def _channel(confined: Any) -> str:
    return str(confined.result.details.get("net_child_id") or "")


def _release(confined: Any) -> None:
    from clio_agent.runtime.net_child_hosts import release_child_hosts  # noqa: PLC0415

    release_child_hosts(_channel(confined))
    confined.release()


def close_programs(session_id: str = "") -> None:
    """End the processes plugins started in a conversation, or in all of them."""

    with _RUNNING_LOCK:
        names = [session_id] if session_id else list(_RUNNING)
        owned = [item for name in names for item in _RUNNING.pop(name, ())]
    for item in owned:
        item.end()


class PluginFence:
    """What a process started for ``scope`` may do, and starting one."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    # ---- what it may do -------------------------------------------------------------

    def folder(self, cwd: str = "") -> Path:
        """Where it runs: ``cwd`` from the conversation's folder."""

        scope, base = self._scope, Path()
        if scope.session_id:
            base = Path(str((scope.session().metadata or {}).get("node_folder") or "") or ".")
        folder = (scope.workspace / base / cwd).resolve()
        if not folder.is_dir():
            raise HostError(HostReason.path_outside, f"cwd={cwd!r} is no folder")
        return folder

    def own_folders(self) -> tuple[Path, Path]:
        """The plugin's scratch folder, and the one for its data."""

        from clio_agent.plugins.servers import plugin_data_dir  # noqa: PLC0415

        return scratch_of(self._scope), plugin_data_dir(self._scope.plugin)

    def writes(self) -> tuple[Path, ...]:
        """The folders it may write."""

        from clio_agent.runtime import sandbox  # noqa: PLC0415

        scratch, data = self.own_folders()
        if self._scope.access is not HostAccess.full:
            return (scratch,)
        root = str(self._scope.workspace)
        with self._conversation():
            shell = sandbox.effective_write_roots(sandbox.PROFILE_SHELL, workspace_root=root)
        return (*shell, scratch, data)

    def _reads(self, environment: Path | None, folders: Sequence[Path]) -> Any:
        from clio_agent.runtime.read_profiles import plugin_worker_profile  # noqa: PLC0415

        scratch, data = self.own_folders()
        opened = self._scope.file.files.values() if self._scope.file is not None else ()
        return plugin_worker_profile(
            self._scope.root or data,
            environment,
            data,
            folders=(self._scope.workspace, scratch, *opened, *folders),
            plugin_id=self._scope.plugin,
        )

    def near(self) -> tuple[tuple[str, int], ...]:
        """The services on this computer and its network the plugin may reach, by port.

        A fence that has a network of its own (Linux) puts each at its address inside.
        """

        from clio_agent.gact.views.hosts import reachable_hosts  # noqa: PLC0415
        from clio_agent.plugins.network_hosts import (  # noqa: PLC0415
            HostPlace,
            place_of,
            split_host,
        )

        scope = self._scope
        declared = scope.declaration.network if scope.declaration is not None else ()
        found: list[tuple[str, int]] = []
        for entry in reachable_hosts(
            scope.app, scope.marketplace, scope.plugin, declared, session_id=scope.session_id
        ):
            if place_of(entry) is not HostPlace.internet:
                host, port = split_host(entry)
                found += [(host, port)] if port else [(host, 80), (host, 443)]
        return tuple(found)

    def npm(self, command: str = "") -> NpmForPrograms | None:
        """The plugin's npm packages for what it starts; ``None`` for a plugin that needs none.

        Only ``node`` as the ``command`` is waited for: anything else waits by itself, if it turns
        out to need one.

        Raises:
            PluginPackagesError: They cannot be installed.
        """

        from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
        from clio_agent.plugins.npm_programs import ready_for  # noqa: PLC0415

        scope = self._scope
        needs = scope.declaration.npm_requirements if scope.declaration is not None else ()
        if not needs or scope.root is None:
            return None
        store = plugin_service(scope.app).store
        return ready_for(command, store, scope.marketplace, scope.plugin, scope.root, needs)

    # ---- starting one ---------------------------------------------------------------

    def start(
        self,
        argv: Sequence[str],
        *,
        folder: Path,
        env: Mapping[str, str],
        writes: Sequence[Path] | None = None,
        environment: Path | None = None,
        reads: Sequence[Path] = (),
        npm: NpmForPrograms | None = None,
    ) -> tuple[FencedProcess, Any]:
        """Start ``argv`` with pipes for its input and output.

        Args:
            argv: The program and its arguments.
            folder: Where it runs.
            env: Its variables beside those every program needs.
            writes: The folders it may write; without them :meth:`writes`.
            environment: The environment of the plugin's packages, for it to read.
            reads: More folders for it to read.
            npm: The plugin's npm packages, for a Node.js program to import.

        Returns:
            The process, and how its fence was composed (``ConfinedSpawn``).

        Raises:
            NotFencedError: Its sandbox could not be set up.
            OSError: The system did not start it.
        """

        from clio_agent.gact.code_mode.kernels import _spawn  # noqa: PLC0415
        from clio_agent.runtime import egress_origin, sandbox  # noqa: PLC0415
        from clio_agent.runtime.command_environment import command_environ  # noqa: PLC0415
        from clio_agent.runtime.fence_loopback_resolve import shell_identity  # noqa: PLC0415
        from clio_agent.runtime.net_child_hosts import restrict_child_hosts  # noqa: PLC0415
        from clio_agent.runtime.task_process_tree import task_spawn_options  # noqa: PLC0415

        root, ended = self._scope.workspace, threading.Event()
        if npm is not None:
            env, reads = {**env, **npm.environment(env)}, (*reads, npm.folder)
        reads_only = self._scope.access is not HostAccess.full
        try:
            with self._conversation():
                confined = sandbox.wrap_confined(
                    argv[0],
                    argv[1:],
                    write_roots=self.writes() if writes is None else writes,
                    net_policy=sandbox.NET_ALLOW_RECORD,
                    profile=sandbox.PROFILE_SHELL,
                    pdeathsig=True,
                    cwd=folder,
                    egress_root=root,
                    read_profile=self._reads(environment, reads),
                    runs_from=[f for f in (self._scope.root, environment, *reads) if f is not None],
                    forward=self.near(),
                    asks=True,
                    cache=self.own_folders()[0] / ".cache" if reads_only else None,
                )
                identity = shell_identity(root)
        except (sandbox.SandboxCompositionError, OSError) as exc:
            raise NotFencedError(f"its sandbox could not be set up: {exc}") from exc
        if channel := _channel(confined):
            egress_origin.serves(channel, identity)
            restrict_child_hosts(channel, (), otherwise=self._reaches(ended))
        try:
            process = _spawn(
                [confined.command, *confined.args],
                cwd=str(folder),
                env=confined.launch_env({**command_environ(()), **env}),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                **task_spawn_options(confined.popen_kwargs),
            )
        except OSError:
            _release(confined)
            raise
        owned = FencedProcess(process, confined, ended)
        with _RUNNING_LOCK:
            name = self._scope.session_id or f"workspace:{self._scope.workspace_id}"
            _RUNNING.setdefault(name, weakref.WeakSet()).add(owned)
        return owned, confined

    def _reaches(self, ended: threading.Event) -> Callable[[str, int, bool], bool]:
        """Whether the plugin may reach a host, asking the person about one nobody declared.

        The rules are those of ``host.web``: a host on the internet over TLS only, never
        CLIO's own service, and a "no" holds while the server runs.
        """

        from clio_agent.plugin_host.web import HostWeb  # noqa: PLC0415
        from clio_agent.runtime.fresh_loop import run_in_new_loop  # noqa: PLC0415

        web, context = HostWeb(self._scope), contextvars.copy_context()

        def reaches(host: str, port: int, plain: bool) -> bool:
            shown = f"[{host}]" if ":" in host else host
            url = f"{'http' if plain else 'https'}://{shown}:{port}"
            try:
                # The connection waits on a thread of the network proxy's.
                context.copy().run(run_in_new_loop, web.check(url, ended))
            except HostError as exc:
                logger.info(
                    "plugin host refused reason=%s plugin=%s host=%s:%s: %s",
                    *(exc.reason, self._scope.plugin, host, port, exc),
                )
                return False
            return True

        return reaches

    @contextmanager
    def _conversation(self) -> Iterator[None]:
        """Bind whose process it is, as a shell command of the conversation has it bound."""

        from clio_agent.gact import context  # noqa: PLC0415
        from clio_agent.gact.node_folders import session_node_folder  # noqa: PLC0415
        from clio_agent.gact.unattended import run_root  # noqa: PLC0415
        from clio_agent.tools.caller_scope import tool_caller_context  # noqa: PLC0415
        from clio_agent.tools.execution import tool_workspace_context  # noqa: PLC0415
        from clio_agent.tools.write_scope import (  # noqa: PLC0415
            tool_read_only_context,
            tool_write_root_context,
        )

        app, sid = self._scope.app, self._scope.session_id
        top = run_root(app, sid) if sid else None
        with ExitStack() as bound:
            bound.callback(context.reset, context.set_app(app))
            bound.callback(context.reset, context.set_session_id(sid))
            bound.enter_context(tool_workspace_context(str(self._scope.workspace)))
            if sid:
                bound.enter_context(tool_caller_context(sid, str(getattr(top, "id", "") or sid)))
                bound.enter_context(tool_write_root_context(session_node_folder(app, sid)))
            bound.enter_context(tool_read_only_context(self._scope.access is not HostAccess.full))
            yield


__all__ = ["FencedProcess", "NotFencedError", "PluginFence", "close_programs"]
