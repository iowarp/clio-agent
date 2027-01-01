"""A dieted stdio transport respawns from the declared command once its plan is gone.

``transport_for`` builds a server's transport when its executor mounts it, and a
learned spawn plan (:mod:`clio_agent.tools.spawn_diet`) is resolved then: the transport
keeps the plan's interpreter as its argv for its whole life. Two things can retire the
plan afterwards while that transport lives on, and every later spawn then exec'd a dead
path ("Failed to execvp …/mcp-environments/<old>/bin/python") and every call answered
"Connection closed" until CLIO restarted:

* ``clio-kit mcp-server --prepare`` replaced the plan's environment (a new source hash,
  or the old one removed as broken), so the plan is dropped ``env_superseded``
  (:func:`record_prepared`);
* the dieted spawn failed to connect, so the plan is dropped ``spawn_failed``.

:class:`DietStdioTransport` checks its plan before each spawn. When the plan is no longer
in the cache it rebuilds its launch from ``transport_for`` (which, with no plan, gives
the declared command inside the same confinement) and spawns that, with the typed reason
``transport_redeclared``. A live session is never touched.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from fastmcp.client.transports import StdioTransport

from clio_agent.runtime import trace
from clio_agent.tools import spawn_diet

#: The typed reason a dieted transport spawns its declared command instead.
TRANSPORT_REDECLARED = "transport_redeclared"


class RootedStdioTransport(StdioTransport):
    """A stdio transport that recreates its missing working directory before it spawns.

    The directory is the conversation's workspace root, which can be deleted while the
    conversation's servers stay mounted; the next spawn would then fail with ENOENT.
    When an :class:`~clio_agent.tools.mcp_stderr.MCPLogSink` is attached (the default
    for every CLIO-managed stdio MCP server), ``connect()`` also routes child stderr
    through a redacted, size-bounded pipe into the server's per-run log file.
    """

    _clio_stderr_sink: Any = None
    _clio_stderr_pipe: Any = None
    _clio_prepare_before_spawn: Callable[[], Any] | None = None
    _clio_prepared_replacement: Any = None
    #: Its server runs in a Windows container of its own.
    _clio_contained: bool = False

    def _apply_prepared_transport(self, fresh: Any) -> None:
        from clio_agent.tools.fleet_serving import net_child_of, stamp_net_child  # noqa: PLC0415

        self.command, self.args, self.env, self.cwd = (
            fresh.command,
            fresh.args,
            fresh.env,
            fresh.cwd,
        )
        self.log_file = getattr(fresh, "log_file", self.log_file)
        self._clio_stderr_sink = getattr(fresh, "_clio_stderr_sink", self._clio_stderr_sink)
        child = net_child_of(fresh)
        if child:
            stamp_net_child(self, child)
        self._clio_prepared_replacement = fresh
        self._clio_prepare_before_spawn = getattr(fresh, "_clio_prepare_before_spawn", None)
        self._clio_contained = getattr(fresh, "_clio_contained", False)

    async def prepare_for_spawn(self) -> None:
        """Finish a deferred build before the caller locks the launcher cache for startup."""

        spawning = self._connect_task is None or self._connect_task.done()
        if spawning and self._clio_prepare_before_spawn is not None:
            import asyncio  # noqa: PLC0415

            prepare = self._clio_prepare_before_spawn
            fresh = await asyncio.to_thread(prepare)
            if fresh is not None and self._clio_prepare_before_spawn is prepare:
                self._apply_prepared_transport(fresh)

    async def connect(self, **kwargs: Any) -> Any:
        """Spawn (or reuse) the server, in its working directory made again if it went."""

        await self.prepare_for_spawn()
        spawning = self._connect_task is None or self._connect_task.done()
        if self.cwd and spawning:
            from clio_agent.tools.mount_failures import recreate_root  # noqa: PLC0415

            recreate_root(str(self.cwd), "missing_before_spawn")
        sink = getattr(self, "_clio_stderr_sink", None)
        if not spawning or sink is None:
            return await super().connect(**kwargs)

        pipe = sink.open_pipe()
        self._clio_stderr_pipe = pipe
        self.log_file = pipe.writer
        try:
            session = await super().connect(**kwargs)
        except BaseException:
            # If the subprocess is still running (e.g. cancelled mid-handshake),
            # draining here would block the event loop while the child holds the
            # pipe open; disconnect() drains it off-loop after the child exits.
            if self._connect_task is None or self._connect_task.done():
                self._clio_stderr_pipe = None
                import asyncio  # noqa: PLC0415

                await asyncio.to_thread(pipe.drain, timeout=0.5)
            raise
        finally:
            self.log_file = pipe.path

        task = self._connect_task
        if task is not None:

            def _close_writer(_task: object) -> None:
                pipe.close_writer()

            task.add_done_callback(_close_writer)
        return session

    async def disconnect(self) -> None:
        """Disconnect the server and flush any trailing child stderr bytes."""

        pipe = getattr(self, "_clio_stderr_pipe", None)
        self._clio_stderr_pipe = None
        try:
            await super().disconnect()
        finally:
            if pipe is not None:
                import asyncio  # noqa: PLC0415

                await asyncio.to_thread(pipe.drain, timeout=0.5)


class DietStdioTransport(RootedStdioTransport):
    """A stdio transport built from a learned plan; it re-declares once the plan is gone."""

    def __init__(
        self,
        *args: Any,
        namespace: str,
        plan_key: str | None,
        rebuild: Callable[[], Any],
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.namespace = namespace
        self.plan_key = plan_key
        self._rebuild = rebuild
        self._replacement: Any = None  # keeps the rebuilt launch's confinement alive

    def _redeclare_if_stale(self) -> None:
        if self.plan_key is None or spawn_diet.plan_cached(self.plan_key):
            return
        fresh = self._rebuild()
        self.command, self.args, self.env, self.cwd = (
            fresh.command,
            fresh.args,
            fresh.env,
            fresh.cwd,
        )
        self.log_file = getattr(fresh, "log_file", self.log_file)
        self._clio_stderr_sink = getattr(fresh, "_clio_stderr_sink", self._clio_stderr_sink)
        # A plan learned again since then is checked the same way on the next spawn.
        self.plan_key = getattr(fresh, "plan_key", None)
        self._replacement = fresh
        trace.event(
            "TOOLS",
            "mcp_spawn_diet_fallback server=%s reason=%s argv0=%s",
            self.namespace,
            TRANSPORT_REDECLARED,
            fresh.command,
        )

    async def connect(self, **kwargs: Any) -> Any:
        """Spawn (or reuse) the server; a spawn whose plan was dropped re-declares first."""

        if self._connect_task is None or self._connect_task.done():
            self._redeclare_if_stale()
        return await super().connect(**kwargs)


def _deferred_provision_builder(spec: Any, cwd: str | None) -> Callable[[], Any]:
    """Provision outside the Windows fence on first spawn, then rebuild the direct launch."""

    def _prepare() -> Any:
        from clio_agent.tools import mcp_prepare  # noqa: PLC0415
        from clio_agent.tools.mcp_config import transport_for  # noqa: PLC0415 - cycle

        if mcp_prepare.builds_outside_fence():
            mcp_prepare.provision(spec.name, spec, cwd=cwd)
        return transport_for(spec, cwd=cwd, starting=True)

    return _prepare


def _left_container(
    transport: RootedStdioTransport, spec: Any, cwd: str | None, line: tuple[str, ...]
) -> Callable[[], Any]:
    """Before a spawn in a Windows container: if the last one ended saying that it needs what no
    container has, the launch beside the agent's commands; else ``None``, and it starts again."""

    def _prepare() -> Any:
        from clio_agent.runtime import windows_containers  # noqa: PLC0415 - heavy
        from clio_agent.tools.mcp_config import transport_for  # noqa: PLC0415 - cycle

        declared = (str(spec.command), *map(str, spec.args))
        if not windows_containers.left(line, _said(transport), declared):
            return None
        sink = transport._clio_stderr_sink
        sink.acted_on = sink.current_offset()  # another version may start in a container again
        return transport_for(spec, cwd=cwd, starting=True)

    return _prepare


def _said(transport: RootedStdioTransport) -> str:
    sink = transport._clio_stderr_sink
    return sink.read_since(sink.acted_on) if sink is not None else ""


async def starts_outside(client: Any) -> bool:
    """Whether ``client``'s server, which just failed to start in its Windows container, said that
    it needs what no container has. Its next start is then beside the agent's commands, and can
    follow at once: it had answered nothing yet."""

    from clio_agent.runtime import windows_containers  # noqa: PLC0415 - heavy

    transport = getattr(client, "transport", None)
    transport = getattr(transport, "original", transport)  # TaskObservationTransport
    if not isinstance(transport, RootedStdioTransport) or not transport._clio_contained:
        return False
    await transport.disconnect()  # which also takes the last of what it said
    return bool(windows_containers.unfit_note(_said(transport)))


def stdio_transport(
    spec: Any,
    cwd: str | None,
    dieted: bool,
    *,
    deferred_provision: bool = False,
    contained: tuple[str, ...] = (),
) -> Callable[..., Any]:
    """The constructor ``transport_for`` builds a stdio transport with.

    A dieted launch gets :class:`DietStdioTransport`, bound to the plan it applied and to
    a rebuild of the same spec; any other launch is a :class:`RootedStdioTransport` (with
    a deferred outside-fence provision hook when ``deferred_provision`` is set, or else one that
    sees whether the command line ``contained`` can stay in its container).
    """

    from clio_agent.tools.mcp_launch_job import install_launch_breakaway  # noqa: PLC0415

    install_launch_breakaway()
    from clio_agent.tools.mcp_config import transport_for  # noqa: PLC0415 - cycle

    make: Callable[..., RootedStdioTransport] = RootedStdioTransport
    if dieted:
        make = partial(
            DietStdioTransport,
            namespace=spec.name,
            plan_key=spawn_diet.plan_key_for(spec.name),
            rebuild=partial(transport_for, spec, cwd=cwd),
        )
    if not deferred_provision and not contained:
        return make

    if contained:
        from clio_agent.runtime import windows_containers  # noqa: PLC0415 - heavy

        windows_containers.stays((str(spec.command), *map(str, spec.args)))

    def _make(*args: Any, **kwargs: Any) -> RootedStdioTransport:
        transport = make(*args, **kwargs)
        transport._clio_contained = not deferred_provision
        transport._clio_prepare_before_spawn = (
            _deferred_provision_builder(spec, cwd)
            if deferred_provision
            else _left_container(transport, spec, cwd, contained)
        )
        return transport

    return _make


def record_prepared(namespace: str, result: Mapping[str, Any]) -> None:
    """Record what ``clio-kit mcp-server --prepare`` reported, and keep the plan true to it."""

    environment = str(result.get("environment") or "")
    trace.event(
        "TOOLS",
        "mcp_prepare_kit_result namespace=%s status=%s environment=%s kit_seconds=%s",
        namespace,
        result.get("status"),
        environment,
        result.get("seconds", ""),
    )
    spawn_diet.environment_prepared(namespace, environment)


__all__ = [
    "TRANSPORT_REDECLARED",
    "DietStdioTransport",
    "RootedStdioTransport",
    "record_prepared",
    "starts_outside",
    "stdio_transport",
]
