"""For which plugin, conversation and call a host is, and what it may therefore read."""

from __future__ import annotations

import asyncio
import contextvars
import threading
import time
from collections.abc import Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio._host_records import CALL_PREFIX
from clio._host_rules import HostAccess
from clio.host import HostError, HostReason
from clio_agent.plugin_host._reads import Reads

if TYPE_CHECKING:
    from clio_agent.gact.views.openings import OpenView
    from clio_agent.plugins.declaration import PluginDeclaration


@dataclass(frozen=True)
class OpenedFile:
    """The file a viewer has open and its companions, or the one ``@`` names a place in, for a
    data function."""

    #: The name the page knows each by, and where it is; the open file first.
    files: Mapping[str, Path]
    media_type: str = ""


class PersonWaits:
    """How long a run of a plugin's code has waited for a person, over all its threads. It does
    not count against the time the code has."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open, self._since, self._total = 0, 0.0, 0.0

    def __enter__(self) -> PersonWaits:
        with self._lock:
            if not self._open:
                self._since = time.monotonic()
            self._open += 1
        return self

    def __exit__(self, *_exc: object) -> None:
        with self._lock:
            self._open -= 1
            if not self._open:
                self._total += time.monotonic() - self._since

    def seconds(self) -> float:
        """The time so far, a question that is open now included."""

        with self._lock:
            return self._total + (time.monotonic() - self._since if self._open else 0.0)


@dataclass(frozen=True)
class OpenedView:
    """The view a data function runs for: where a person is asked when there is no
    conversation, how long they were waited for, and what the function read."""

    view: OpenView
    waits: PersonWaits = field(default_factory=PersonWaits)
    reads: Reads = field(default_factory=Reads)


@dataclass(frozen=True)
class HostScope:
    """One run of a plugin's code.

    Attributes:
        app: The server's application.
        plugin: The plugin's id.
        session_id: The conversation; empty for a view opened outside one.
        workspace_id: The workspace.
        call: The tool call that runs the code, as ``call:<conversation>/<id>``.
        turn: The turn.
        access: What kind of code it is.
        declaration: The plugin as its files state it.
        marketplace: Where the plugin is from, for the hosts the person approved.
        root: The folder of the plugin.
        part: What of the plugin runs, by name: a tool, a hook's id. A tool and a hook on its
            call have the same ``call``.
        step: The step of the agent that made the call, and the call's place in it.
        tools: The tools the agent has now, by name.
        original: The tool this one replaces.
        file: The file a viewer has open.
        opened: The view a data function runs for.
        asks: Whether the person may be asked for what the run may not do by itself. What lists
            something while they type never asks: it is refused.
    """

    app: Any
    plugin: str
    session_id: str = ""
    workspace_id: str = ""
    call: str = ""
    turn: str = ""
    access: HostAccess = HostAccess.full
    declaration: PluginDeclaration | None = None
    marketplace: str = ""
    root: Path | None = None
    part: str = ""
    step: tuple[str, int] = ("", 0)
    tools: Mapping[str, Any] | None = None
    original: Any = None
    file: OpenedFile | None = None
    opened: OpenedView | None = None
    asks: bool = True

    @property
    def state(self) -> Any:
        """The application's state, where its stores are."""

        return self.app.state

    @property
    def history(self) -> Any:
        """The one writer of the task layer, and of records."""

        return self.app.state.task_history

    def require_conversation(self) -> str:
        """The conversation, or the error of a view opened outside one."""

        if not self.session_id:
            raise HostError(
                HostReason.no_conversation, "this view was opened outside a conversation"
            )
        return self.session_id

    def session(self, session_id: str = "") -> Any:
        """The stored conversation, or the error that it is gone."""

        wanted = session_id or self.require_conversation()
        found = self.state.sessions.get(wanted)
        if found is None:
            raise HostError(HostReason.no_conversation, f"the conversation {wanted} is gone")
        return found

    @cached_property
    def workspace(self) -> Path:
        """The folder of the workspace."""

        row = self.state.workspaces.get(self.workspace_id) if self.workspace_id else None
        root = str(getattr(row, "root_path", "") or "")
        if not root:
            raise HostError(HostReason.path_outside, "this conversation has no workspace folder")
        return Path(root)

    def call_reference(self, call_id: str, session_id: str = "") -> str:
        """The reference of a call by its id."""

        return f"{CALL_PREFIX}{session_id or self.session_id}/{call_id}"

    def waiter(self) -> Any:
        """Who waits for a task of this conversation, for ``TaskOperations.wait``.

        A turn's own wait ends when the turn is stopped. With no turn there is none to stop,
        and the wait is not that of the conversation's last, ended one.
        """

        from dataclasses import replace  # noqa: PLC0415

        caller = self.state.conversations.caller(self.require_conversation())
        own = self.history.latest_assignment(self.session_id)
        running = own is not None and own.terminal_at is None
        return caller if running else replace(caller, human_action=True)

    # ---- which conversations -------------------------------------------------------

    def below(self) -> set[str]:
        """This conversation and every one it gave work to, at any depth."""

        history = self.history
        found = {self.require_conversation()}
        own = history.latest_assignment(self.session_id)
        if own is not None:
            for handle in history.descendant_handles(own.handle):
                task = history.task_snapshot(handle)
                if task is not None and task.kind in ("Session", "Subagent"):
                    found.add(task.owner.session_id)
        return found

    def reach(self, conversation: str) -> str:
        """``conversation`` if this plugin may read what it recorded.

        That is this one and those below it, and any of the workspace that holds records of
        the plugin: it ran there when it wrote them.

        Raises:
            HostError: ``scope_unavailable``.
        """

        if not conversation or conversation == self.session_id:
            return self.require_conversation()
        if self.in_workspace(conversation):
            from clio_agent.plugin_host._record_store import holds_records  # noqa: PLC0415

            if holds_records(self.app, self.plugin, conversation) or (
                self.session_id and conversation in self.below()
            ):
                return conversation
        raise HostError(
            HostReason.scope_unavailable,
            f"{conversation!r} is not of this conversation and holds no records of {self.plugin}",
        )

    def in_workspace(self, conversation: str) -> bool:
        """Whether a conversation is one of this workspace."""

        session = self.state.sessions.get(conversation)
        return session is not None and str(session.workspace_id or "") == self.workspace_id


async def on_app_loop[T](app: Any, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """Await ``work`` on the server's event loop, from whichever loop this one is.

    A tool or a hook may run on a loop of its own, and the task layer's waits belong to the
    server's. The work is CLIO's own and no step of the turn the plugin's code runs in, so it
    does not get that turn's context, as with what a person starts from the app.
    """

    loop = getattr(app.state, "mcp_app_loop", None)
    here, context = asyncio.get_running_loop(), contextvars.Context()
    if loop is None or loop is here:
        return await here.create_task(work(), context=context)
    sent = context.run(asyncio.run_coroutine_threadsafe, work(), loop)
    return await asyncio.wrap_future(sent)


def first(rows: Iterable[Any], default: Any = None) -> Any:
    """The first of ``rows``."""

    return next(iter(rows), default)


__all__ = ["HostScope", "OpenedFile", "OpenedView", "PersonWaits", "first", "on_app_loop"]
