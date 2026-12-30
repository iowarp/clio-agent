"""``host.processes``: programs inside the conversation's fence.

A program a plugin starts writes what a shell command of the conversation may write, and the
plugin's own two folders; from a tool marked read-only, only its scratch folder. It reaches the
hosts its plugin may reach, reads what the plugin's process may read, and sees no credential.
"""

from __future__ import annotations

import subprocess
import threading
import weakref
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

from clio._host_rules import HostAccess, ProgramRun, check_argv, not_started
from clio.host import HostError, HostReason, ProcessResult
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host._scope import HostScope
from clio_agent.plugin_host.paths import scratch_folder

#: The semantic event of a program a plugin started.
EVENT_TYPE = "plugin.process.started"
#: The programs that run now, by conversation, to end them with it.
_RUNNING: dict[str, weakref.WeakSet[Any]] = {}
_RUNNING_LOCK = threading.Lock()


class _Owned:
    """What one program holds of the server until it ends."""

    def __init__(self, process: subprocess.Popen[bytes], confined: Any) -> None:
        from clio_agent.runtime.task_process_tree import TaskProcessTree  # noqa: PLC0415

        self._lock = threading.Lock()
        self._confined = confined
        self._tree: Any = TaskProcessTree(process.pid)

    def end(self) -> None:
        """Stop it and what it started, and give back its network channel. Once."""

        from clio_agent.runtime.net_child_hosts import release_child_hosts  # noqa: PLC0415

        with self._lock:
            tree, self._tree = self._tree, None
        if tree is None:
            return
        try:
            tree.terminate()
        finally:
            tree.close()
            release_child_hosts(_channel(self._confined))
            self._confined.release()


def _channel(confined: Any) -> str:
    return str(confined.result.details.get("net_child_id") or "")


def close_programs(session_id: str = "") -> None:
    """End the programs plugins started in a conversation, or in all of them."""

    with _RUNNING_LOCK:
        names = [session_id] if session_id else list(_RUNNING)
        owned = [item for name in names for item in _RUNNING.pop(name, ())]
    for item in owned:
        item.end()


class HostProcesses:
    """:class:`clio.host.Processes` in the sandbox."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    async def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str = "",
        env: Mapping[str, str] | None = None,
        stdin: str = "",
        timeout: float | None = None,
    ) -> ProcessResult:
        """:meth:`clio.host.Processes.run`."""

        running = await run_off_loop(self._started, check_argv(argv), cwd, env)
        running.feed(stdin)
        try:
            return await running.wait(timeout)
        except BaseException:
            await running.stop()
            raise

    async def start(
        self,
        argv: Sequence[str],
        *,
        cwd: str = "",
        env: Mapping[str, str] | None = None,
        stdin: str = "",
    ) -> ProgramRun:
        """:meth:`clio.host.Processes.start`."""

        running = await run_off_loop(self._started, check_argv(argv), cwd, env)
        if stdin:
            await running.write(stdin)
        return running

    def _started(self, argv: list[str], cwd: str, env: Mapping[str, str] | None) -> ProgramRun:
        from clio_agent.gact.code_mode.kernels import _spawn  # noqa: PLC0415
        from clio_agent.runtime import egress_origin, sandbox  # noqa: PLC0415
        from clio_agent.runtime.command_environment import command_environ  # noqa: PLC0415
        from clio_agent.runtime.fence_loopback_resolve import shell_identity  # noqa: PLC0415
        from clio_agent.runtime.net_child_hosts import restrict_child_hosts  # noqa: PLC0415
        from clio_agent.runtime.task_process_tree import task_spawn_options  # noqa: PLC0415

        folder = self._folder(cwd)
        root = self._scope.workspace
        try:
            with self._conversation():
                confined = sandbox.wrap_confined(
                    argv[0],
                    argv[1:],
                    write_roots=self._writes(),
                    net_policy=sandbox.NET_ALLOW_RECORD,
                    profile=sandbox.PROFILE_SHELL,
                    pdeathsig=True,
                    cwd=folder,
                    egress_root=root,
                    read_profile=self._reads(),
                )
        except (sandbox.SandboxCompositionError, OSError) as exc:
            raise not_started(argv, f"its sandbox could not be set up: {exc}") from exc
        if channel := _channel(confined):
            egress_origin.serves(channel, shell_identity(root))
            restrict_child_hosts(channel, self._hosts())
        clean = {**command_environ(()), **{name: str(v) for name, v in (env or {}).items()}}
        try:
            process = _spawn(
                [confined.command, *confined.args],
                cwd=str(folder),
                env=confined.launch_env(clean),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                **task_spawn_options(confined.popen_kwargs),
            )
        except OSError as exc:
            confined.release()
            raise not_started(argv, exc) from exc
        owned = _Owned(process, confined)
        with _RUNNING_LOCK:
            _RUNNING.setdefault(self._scope.session_id, weakref.WeakSet()).add(owned)
        self._record(argv, process.pid)
        return ProgramRun(process, owned.end)

    def _record(self, argv: Sequence[str], pid: int) -> None:
        """Say which program the plugin started. Its arguments may hold anything, so they are
        not kept."""

        from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

        scope, program = self._scope, Path(argv[0]).name
        _emit_semantic_event(
            scope.app,
            scope.session_id,
            EVENT_TYPE,
            turn_id=scope.turn,
            status="running",
            summary=f"{scope.plugin} started {program}.",
            actor={"role": "plugin", "plugin": scope.plugin},
            subject={"program": program, "call": scope.call},
            payload={"plugin": scope.plugin, "program": program, "pid": pid, "call": scope.call},
        )

    # ---- the fence ------------------------------------------------------------------

    def _folder(self, cwd: str) -> Path:
        base = Path(str((self._scope.session().metadata or {}).get("node_folder") or "") or ".")
        folder = (self._scope.workspace / base / cwd).resolve()
        if not folder.is_dir():
            raise HostError(HostReason.path_outside, f"cwd={cwd!r} is no folder")
        return folder

    def _own_folders(self) -> tuple[Path, Path]:
        from clio_agent.plugins.servers import plugin_data_dir  # noqa: PLC0415

        return (
            scratch_folder(self._scope.require_conversation(), self._scope.plugin),
            plugin_data_dir(self._scope.plugin),
        )

    def _writes(self) -> tuple[Path, ...]:
        from clio_agent.runtime import sandbox  # noqa: PLC0415

        scratch, data = self._own_folders()
        if self._scope.access is not HostAccess.full:
            return (scratch,)
        root = str(self._scope.workspace)
        return (
            *sandbox.effective_write_roots(sandbox.PROFILE_SHELL, workspace_root=root),
            scratch,
            data,
        )

    def _reads(self) -> Any:
        from clio_agent.runtime.read_profiles import plugin_worker_profile  # noqa: PLC0415

        scratch, data = self._own_folders()
        return plugin_worker_profile(
            self._scope.root or data,
            None,
            data,
            folders=(self._scope.workspace, scratch),
            plugin_id=self._scope.plugin,
        )

    def _hosts(self) -> tuple[str, ...]:
        from clio_agent.gact.views.hosts import reachable_hosts  # noqa: PLC0415
        from clio_agent.plugins.network_hosts import split_host  # noqa: PLC0415

        declared = self._scope.declaration.network if self._scope.declaration is not None else ()
        found = reachable_hosts(
            self._scope.app, self._scope.marketplace, self._scope.plugin, declared
        )
        return tuple(dict.fromkeys(split_host(entry)[0] for entry in found))

    @contextmanager
    def _conversation(self) -> Iterator[None]:
        """Bind whose program it is, as a shell command of the conversation has it bound."""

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
        top = run_root(app, sid)
        with ExitStack() as bound:
            bound.callback(context.reset, context.set_app(app))
            bound.callback(context.reset, context.set_session_id(sid))
            bound.enter_context(tool_workspace_context(str(self._scope.workspace)))
            bound.enter_context(tool_caller_context(sid, str(getattr(top, "id", "") or sid)))
            bound.enter_context(tool_write_root_context(session_node_folder(app, sid)))
            bound.enter_context(
                tool_read_only_context(self._scope.access is not HostAccess.full)
            )
            yield


__all__ = ["EVENT_TYPE", "HostProcesses", "close_programs"]
