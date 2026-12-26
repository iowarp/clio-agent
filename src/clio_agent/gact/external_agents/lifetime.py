"""Single ownership of live peer adapters across plugin-store generations."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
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
        self._checkpoints: dict[str, tuple[str, asyncio.Event]] = {}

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
    async def session(self, sid: str, *, checkpoint_peer: str = "") -> AsyncIterator[None]:
        """Keep normal launch serialization, but pin only the restoring session and its owner."""
        async with self._session_lock:
            if sid in self._checkpoints:
                raise ExternalAgentError("Checkpoint in progress", reason="checkpoint_busy")
            if not checkpoint_peer:
                yield
                return
            done = asyncio.Event()
            self._checkpoints[sid] = (checkpoint_peer, done)
        try:
            yield
        finally:
            del self._checkpoints[sid]
            done.set()

    async def reconcile(
        self,
        revision: Revision,
        declarations: dict[str, ExternalAgentDeclaration],
        retire: Callable[[ExternalAgent], Coroutine[Any, Any, None]],
        *,
        starting: str = "",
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
        while True:
            async with self._session_lock:
                held = dict(self._checkpoints.values())
                # A start for another peer need not join a pending plugin replacement.
                if starting:
                    stale = [a for a in stale if a.id == starting or a.id not in held]
                with self._lock:
                    if not self.current(revision):
                        return
                    waiting = next((held[a.id] for a in stale if a.id in held), None)
                    if waiting is None:
                        detached = [
                            self.agents.pop(agent.id)
                            for agent in stale
                            if self.agents.get(agent.id) is agent
                        ]
                        break
            await waiting.wait()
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
        for _, done in list(self._checkpoints.values()):
            await done.wait()
        with self._lock:
            agents = list(self.agents.values())
            self.agents.clear()
        pending = [task for task in self._retiring if task is not caller]
        if pending:
            try:
                await join_cleanup(self._join(pending))
            except Exception:
                logger.exception("external_agent_retirement_failed")
        return agents
