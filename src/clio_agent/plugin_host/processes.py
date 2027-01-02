"""``host.processes``: programs inside the conversation's fence.

A program a plugin starts has the fence of the plugin's own process
(:mod:`clio_agent.plugin_host._fence`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from clio._host_rules import ProgramRun, check_argv, not_started
from clio.host import ProcessResult
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host._fence import NotFencedError, PluginFence, close_programs
from clio_agent.plugin_host._scope import HostScope
from clio_agent.plugins.environment_errors import PluginPackagesError

#: The semantic event of a program a plugin started.
EVENT_TYPE = "plugin.process.started"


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
            return _explained(argv, await running.wait(timeout))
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
        fence = PluginFence(self._scope)
        given = {name: str(value) for name, value in (env or {}).items()}
        try:
            owned, _ = fence.start(
                argv, folder=fence.folder(cwd), env=given, npm=fence.npm(argv[0])
            )
        except (NotFencedError, PluginPackagesError, OSError) as exc:
            raise not_started(argv, exc) from exc
        self._record(argv, owned.process.pid)
        return ProgramRun(owned.process, owned.end)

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


def _explained(argv: Sequence[str], result: ProcessResult) -> ProcessResult:
    """``result`` with CLIO's words where its program needs what no Windows container has. It
    runs beside the agent's commands from then on."""

    from clio_agent.runtime import sandbox, windows_containers  # noqa: PLC0415

    state = sandbox.current_state()
    if not result.exit_code or state is None or not windows_containers.usable(state.details):
        return result
    note = windows_containers.left(argv, result.stderr)
    return replace(result, stderr=f"{result.stderr.rstrip()}\n{note}\n") if note else result


__all__ = ["EVENT_TYPE", "HostProcesses", "close_programs"]
