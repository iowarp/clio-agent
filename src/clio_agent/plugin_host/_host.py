"""``host_for``: the ``PluginHost`` of one run of a plugin's code."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from concurrent.futures import Future
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio._host_rules import GuardedHost, HostAccess
from clio.host import Capability, HostError, HostReason
from clio_agent.gact import context as _ctx
from clio_agent.plugin_host import _wire
from clio_agent.plugin_host._caller import PAGE_TOOLS
from clio_agent.plugin_host._declared import installed
from clio_agent.plugin_host._scope import HostScope, OpenedFile, OpenedView
from clio_agent.plugin_host.artifacts import HostArtifacts
from clio_agent.plugin_host.calls import HostCallsRead
from clio_agent.plugin_host.context import HostContext
from clio_agent.plugin_host.file import HostFile
from clio_agent.plugin_host.models import HostModels
from clio_agent.plugin_host.paths import HostPaths
from clio_agent.plugin_host.processes import HostProcesses
from clio_agent.plugin_host.questions import HostQuestions
from clio_agent.plugin_host.records import HostRecords
from clio_agent.plugin_host.session import HostSession
from clio_agent.plugin_host.settings import HostSettings
from clio_agent.plugin_host.tasks import HostTasks
from clio_agent.plugin_host.tools import HostTools
from clio_agent.plugin_host.web import HostWeb
from clio_agent.tools.step_place import STEP_PLACE

if TYPE_CHECKING:
    from clio_agent.plugins.declaration import PluginDeclaration

_PARTS: Mapping[Capability, Callable[[HostScope], Any]] = {
    Capability.session: HostSession,
    Capability.context: HostContext,
    Capability.records: HostRecords,
    Capability.calls: HostCallsRead,
    Capability.tools: HostTools,
    Capability.processes: HostProcesses,
    Capability.questions: HostQuestions,
    Capability.models: HostModels,
    Capability.artifacts: HostArtifacts,
    Capability.tasks: HostTasks,
    Capability.settings: HostSettings,
    Capability.paths: HostPaths,
    Capability.web: HostWeb,
    Capability.file: HostFile,
}


class _Traced:
    """One capability, with each use of it written to the trace."""

    def __init__(self, part: Any, scope: HostScope, capability: Capability) -> None:
        self._part, self._scope, self._capability = part, scope, capability

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._part, name)
        scope = self._scope
        if name.startswith("_"):
            return found
        if scope.opened is not None:
            found = scope.opened.reads.noted(self._capability, name, found, scope.file)
        if not callable(found):
            return found
        from clio_agent.runtime import trace  # noqa: PLC0415

        trace.event(
            "PLUGIN-HOST",
            "host.%s.%s plugin=%s session=%s call=%s",
            self._capability,
            name,
            scope.plugin,
            scope.session_id,
            scope.call,
        )
        return found


class ServerHost(GuardedHost):
    """The ``PluginHost`` CLIO gives a plugin's code. Make one with :func:`host_for`."""

    def __init__(self, scope: HostScope, capabilities: Collection[Capability]) -> None:
        super().__init__(scope.plugin, capabilities, scope.access)
        self.scope = scope
        # Read here, off the event loop: its values are attributes, which cannot wait.
        self._session = HostSession(scope)
        #: What a plugin's process holds of the server by id: the programs it started, and the
        #: work it runs beside the turn (:mod:`._serve`).
        self.programs: dict[str, Any] = {}
        self.work: dict[str, Future[Any]] = {}

    def session_values(self) -> dict[str, Any]:
        """The values of ``host.session``, for a plugin's process, which is given them all."""

        self.use(Capability.session)
        return {name: getattr(self._session, name) for name in _wire.session_values()}

    def part(self, capability: Capability) -> Any:
        """What answers for one capability."""

        made = self._session if capability is Capability.session else _PARTS[capability](self.scope)
        return _Traced(made, self.scope, capability)


def host_for(
    plugin_id: str,
    capabilities: Collection[str] | None,
    session: str,
    *,
    app: Any = None,
    access: HostAccess = HostAccess.full,
    workspace: str = "",
    call: str | None = None,
    turn: str | None = None,
    step: tuple[str, int] | None = None,
    part: str = "",
    declaration: PluginDeclaration | None = None,
    marketplace: str = "",
    root: Path | None = None,
    tools: Mapping[str, Any] | None = None,
    original: Any = None,
    file: OpenedFile | None = None,
    opened: OpenedView | None = None,
    asks: bool = True,
) -> ServerHost:
    """The host of one run of a plugin's code.

    It reads the stores, so call it off the event loop.

    Args:
        plugin_id: The plugin.
        capabilities: What it may use; ``None``: what its class lists.
        session: The conversation; empty for a view opened outside one.
        app: The server's application; without it, the one of the turn that runs.
        access: ``read_only`` for a tool marked read-only, ``data`` for a data function.
        workspace: The workspace's id. Needed only outside a conversation.
        call: The reference of the tool call the code runs for, empty for none; ``None``: that
            of the call that runs in this context.
        turn: The turn; ``None``: the one that runs in this context.
        step: The step of the agent that made the call, and the call's place in it; ``None``:
            those of the call that runs in this context.
        part: The name of the tool, or the id of the hook or command, that runs.
        declaration: The plugin as its files state it: its roles, settings, subagents, hosts.
            Without it, that of the conversation's plugin with this id, with ``marketplace``
            and ``root``.
        marketplace: Where the plugin is from.
        root: The plugin's folder.
        tools: The tools the agent has, by name; without them, those of the loop that runs in
            this context.
        original: The tool this one replaces.
        file: The file a viewer has open.
        opened: The view a data function runs for.
        asks: ``False``: what would be a question to the person is refused.

    Raises:
        HostError: ``no_conversation`` when the conversation is gone.
    """

    running = app if app is not None else _ctx.active_app()
    if running is None:
        raise RuntimeError("a plugin's host needs the server's application")
    here = bool(session) and _ctx.active_session_id() == session
    if here:
        call = _call_here(session) if call is None else call
        turn = _ctx.active_turn_id() if turn is None else turn
        step = STEP_PLACE.get() if step is None else step
        tools = tools if tools is not None else _tools_here(session)
    if session:
        found = running.state.sessions.get(session)
        if found is None:
            raise HostError(HostReason.no_conversation, f"the conversation {session} is gone")
        workspace = str(found.workspace_id or "")
        if declaration is None and (own := installed(running, session, plugin_id)) is not None:
            declaration, marketplace, root = own.declaration, own.marketplace, own.root
    if capabilities is None:
        capabilities = declaration.capabilities if declaration is not None else ()
    scope = HostScope(
        app=running,
        plugin=plugin_id,
        session_id=session,
        workspace_id=workspace,
        call=call or "",
        turn=turn or "",
        access=access,
        declaration=declaration,
        marketplace=marketplace,
        root=root,
        part=part,
        step=step or ("", 0),
        tools=tools,
        original=original,
        file=file,
        opened=opened,
        asks=asks,
    )
    return ServerHost(scope, [Capability(str(name)) for name in capabilities])


def _call_here(session: str) -> str:
    from clio._host_records import CALL_PREFIX  # noqa: PLC0415
    from clio_agent.gact.artifacts.observer_bridge import current_call_id  # noqa: PLC0415
    from clio_agent.tools.task_call_context import TASK_CALL  # noqa: PLC0415

    name = current_call_id() or TASK_CALL.get().invocation_id
    return f"{CALL_PREFIX}{session}/{name}" if name else ""


def _tools_here(session: str) -> Mapping[str, Any] | None:
    from clio_agent.gact.agents.clio_react import active_loop  # noqa: PLC0415

    loop = active_loop()
    return loop.agent.tools if loop is not None and loop.session == session else PAGE_TOOLS.get()


__all__ = ["ServerHost", "host_for"]
