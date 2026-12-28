"""Single ownership of live peer adapters across plugin-store generations."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.external_agents.types import (
    ExternalAgent,
    ExternalAgentDeclaration,
    ExternalAgentError,
)
from clio_agent.gact.off_loop import join_cleanup

logger = logging.getLogger(__name__)
Revision = tuple[int, int, int]


def split_cleanup_exceptions(
    exc: BaseException,
) -> tuple[list[BaseException], asyncio.CancelledError | None]:
    """Flatten ``BaseExceptionGroup`` leaves into real failures vs cancellation."""
    errors: list[BaseException] = []
    cancelled: asyncio.CancelledError | None = None
    stack: list[BaseException] = [exc]
    while stack:
        item = stack.pop()
        if isinstance(item, BaseExceptionGroup):
            stack.extend(reversed(item.exceptions))
        elif isinstance(item, asyncio.CancelledError):
            if cancelled is None:
                cancelled = item
        else:
            errors.append(item)
    return errors, cancelled


@dataclass
class _SessionUse:
    peer: str
    checkpoint: bool
    released: asyncio.Event = field(default_factory=asyncio.Event)


class PeerRegistry:
    """Publish peers atomically; only the serving loop may detach and close them."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._lock = threading.Lock()
        self._closed = False
        self.agents: dict[str, ExternalAgent] = {}
        self._retiring: dict[asyncio.Task[None], str] = {}
        self._sessions: dict[str, _SessionUse] = {}

    def current(self, revision: Revision) -> bool:
        return not self._closed and plugin_service(self._app).store.revision() == revision

    def bind(
        self,
        decl: ExternalAgentDeclaration,
        revision: Revision,
        create: Callable[[ExternalAgentDeclaration], ExternalAgent],
    ) -> ExternalAgent:
        """Even synchronous command/launcher lookups must never overwrite an owner."""
        candidate = None
        while True:
            with self._lock:
                if not self.current(revision):
                    raise ExternalAgentError("Peer catalog changed", reason="plugin_store_changed")
                owner = self.agents.get(decl.id)
                if owner is not None:
                    if owner.declaration == decl:
                        return owner
                    raise ExternalAgentError(
                        "Peer is being replaced", reason="external_agent_plugin_changed"
                    )
                if candidate is not None:
                    self.agents[decl.id] = candidate
                    return candidate
            # Protocol constructors are extensible. Recheck ownership after calling one.
            candidate = create(decl)

    def retiring(self, agent_id: str) -> bool:
        """A successor must not start a transport or acquire grants until teardown ends."""
        return agent_id in self._retiring.values()

    @asynccontextmanager
    async def session(
        self, sid: str, peer: str, *, checkpoint: bool = False, closing: bool = False
    ) -> AsyncIterator[None]:
        """Own one session and pin its peer until the operation has settled."""
        # Only the serving loop changes reservations. Never await between checking
        # the slot and claiming it, or between checking pins and detaching a peer.
        while active := self._sessions.get(sid):
            if active.checkpoint and not closing:
                raise ExternalAgentError("Checkpoint in progress", reason="checkpoint_busy")
            await active.released.wait()
        if self._closed or self.retiring(peer):
            raise ExternalAgentError("Peer is retiring", reason="external_agent_plugin_changed")
        use = self._sessions[sid] = _SessionUse(peer, checkpoint)
        try:
            yield
        finally:
            del self._sessions[sid]
            use.released.set()

    async def reconcile(
        self,
        revision: Revision,
        declarations: dict[str, ExternalAgentDeclaration],
        retire: Callable[[ExternalAgent], Coroutine[Any, Any, None]],
        *,
        starting: str = "",
    ) -> None:
        """Only a changed peer needs to serialize with startup, never a normal listing."""
        while True:
            with self._lock:
                if not self.current(revision):
                    return
                stale = {
                    key
                    for key, agent in self.agents.items()
                    if declarations.get(key) != agent.declaration
                }
                held = {use.peer: use.released for use in self._sessions.values()}
                if starting:
                    stale.difference_update(held.keys() - {starting})
                waiting = next((held[key] for key in stale if key in held), None)
                if waiting is None:
                    detached = [self.agents.pop(key) for key in stale]
                    break
            await waiting.wait()
        # A transport can call back into the manager while closing. Join only
        # the retirements we own, outside the lock, even on request cancellation.
        if detached:
            tasks = {asyncio.create_task(retire(agent)): agent.id for agent in detached}
            self._retiring.update(tasks)
            try:
                await join_cleanup(self._join(list(tasks)))
            finally:
                for task in tasks:
                    del self._retiring[task]

    @staticmethod
    async def _join(tasks: list[asyncio.Task[None]]) -> None:
        results = await asyncio.gather(*tasks, return_exceptions=True)
        errors: list[BaseException] = []
        cancelled: asyncio.CancelledError | None = None
        for result in results:
            if isinstance(result, BaseException):
                real, cancel_exc = split_cleanup_exceptions(result)
                errors.extend(real)
                if cancelled is None and cancel_exc is not None:
                    cancelled = cancel_exc
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup(
                f"External agent retirement failed ({len(errors)} error(s))",
                errors,
            )
        if cancelled is not None:
            raise cancelled

    async def shutdown(
        self,
        caller: asyncio.Task[Any] | None,
        *,
        errors: list[BaseException] | None = None,
        cancelled: list[asyncio.CancelledError] | None = None,
    ) -> list[ExternalAgent]:
        """Prevent late publication and transfer the remaining peers to service shutdown."""
        with self._lock:
            self._closed = True
        for use in list(self._sessions.values()):
            await use.released.wait()
        with self._lock:
            agents = list(self.agents.values())
            self.agents.clear()
        pending = [task for task in self._retiring if task is not caller]
        if pending:
            try:
                await join_cleanup(self._join(pending))
            except BaseException as exc:
                real_errors, cancel_exc = split_cleanup_exceptions(exc)
                for err in real_errors:
                    logger.exception(
                        "external_agent_retirement_failed",
                        exc_info=(type(err), err, err.__traceback__),
                    )
                if errors is not None:
                    errors.extend(real_errors)
                elif real_errors and not agents:
                    if len(real_errors) == 1:
                        raise real_errors[0] from None
                    raise BaseExceptionGroup(
                        f"External agent retirement failed ({len(real_errors)} error(s))",
                        real_errors,
                    ) from None
                if cancel_exc is not None:
                    if cancelled is not None:
                        cancelled.append(cancel_exc)
                    elif not agents and not real_errors:
                        raise cancel_exc from None
        return agents
