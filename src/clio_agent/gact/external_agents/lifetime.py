"""Single ownership of live peer adapters across plugin-store generations."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Coroutine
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


class PeerRegistry:
    """Publish peers atomically; only the serving loop may detach and close them."""

    def __init__(self, app: Any, session_lock: asyncio.Lock) -> None:
        self._app = app
        self._session_lock = session_lock
        self._lock = threading.Lock()
        self._closed = False
        self.agents: dict[str, ExternalAgent] = {}
        self._retiring: dict[asyncio.Task[None], str] = {}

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

    async def reconcile(
        self,
        revision: Revision,
        declarations: dict[str, ExternalAgentDeclaration],
        retire: Callable[[ExternalAgent], Coroutine[Any, Any, None]],
    ) -> None:
        """Only a changed peer needs to serialize with startup, never a normal listing."""
        with self._lock:
            stale = [
                agent
                for key, agent in self.agents.items()
                if declarations.get(key) != agent.declaration
            ]
        if not stale:
            return
        async with self._session_lock:
            with self._lock:
                if not self.current(revision):
                    return
                detached = [
                    self.agents.pop(agent.id)
                    for agent in stale
                    if self.agents.get(agent.id) is agent
                ]
        # A transport can call back into the manager while closing. Join only
        # the retirements we own, outside both locks, even on request cancellation.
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
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def shutdown(self, caller: asyncio.Task[Any] | None) -> list[ExternalAgent]:
        """Prevent late publication and transfer the remaining peers to service shutdown."""
        async with self._session_lock:
            with self._lock:
                self._closed = True
                agents = list(self.agents.values())
                self.agents.clear()
        pending = [task for task in self._retiring if task is not caller]
        if pending:
            try:
                await join_cleanup(self._join(pending))
            except Exception:
                logger.exception("external_agent_retirement_failed")
        return agents
