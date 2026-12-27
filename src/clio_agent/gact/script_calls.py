"""Calls the server makes to functions that live in a script: its tools and its hooks.

A script's ``@tool`` and ``@hook`` functions stay in the script's process
(``docs/design/sdk/script-sdk-plan.md``, 5.4 and 5.7). When the agent calls such a tool, or
an event reaches such a hook, the calling thread waits here (:meth:`ScriptCalls.call`)
while the script answers over the API (:mod:`clio_agent.gact.routes.script_calls`)::

    POST   /v1/sessions/{root}/script-calls/watch       the script asks for calls (long poll)
    POST   /v1/sessions/{root}/script-calls/{id}/answer what the function returned
    GET    /v1/sessions/{root}/script-calls             whether a script answers, and what waits
    DELETE /v1/sessions/{root}/script-calls/hosts/{id}  the script stops answering

This is a surface of its own and not a kind of pending interaction
(:mod:`clio_agent.gact.routes.interactions`). An interaction is a request to a person: the
app counts it as needing attention, it may wait for days, and its list is projected from
four ledgers on every read. A script call is a program's, is answered in milliseconds,
happens on every matching tool call, and must end at once when its program is gone.

**Who answers.** The script *hosts* its functions for one conversation: the root session
and every subagent below it. The open ``watch`` request is the proof that it is there. When
the script closes the session it says so; when its process dies the connection drops, and
the conversation is offline :data:`GRACE_S` later. A call with nobody to answer fails with
:class:`ScriptOffline` instead of waiting. The latest script to watch a conversation is its
host, and an earlier one is told that it was replaced.

Everything is in memory: a call lives as long as the thread that waits for it, and neither
survives the server. The transcript keeps the call and its result like any tool's.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from clio_agent.gact.events import Event

logger = logging.getLogger(__name__)

#: Seconds without an open watch after which a script counts as gone: the time between two
#: long polls, or a reconnect.
GRACE_S = 5.0
#: How often a waiting call looks whether its turn was stopped or its script is gone.
_CHECK_S = 0.1
_FORGET_S = 600.0
#: How many conversations are remembered as left by their script.
_LEFT_KEPT = 1024

Kind = Literal["tool", "hook"]


class ScriptCallError(Exception):
    """A call that got no answer from the script."""


class ScriptOffline(ScriptCallError):
    """No script answers for the conversation (any more).

    ``started``: the script had received the call, so the function may have run.
    """

    def __init__(self, *, started: bool = False) -> None:
        super().__init__("the script that answers this conversation is not running")
        self.started = started


class ScriptCallStopped(ScriptCallError):
    """The turn the call belongs to was stopped."""


class ScriptCallTimeout(ScriptCallError):
    """The script did not answer in time."""


@dataclass(frozen=True)
class ScriptAnswer:
    """What the script sent back: the function's value, or the error it raised."""

    value: Any = None
    #: ``{"type", "message"}`` and what else the script says of the failure.
    error: Mapping[str, Any] | None = None


@dataclass(eq=False)
class _Host:
    id: str
    loop: asyncio.AbstractEventLoop
    loop_thread: int
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    #: Watch requests open now, and when the last one ended.
    watching: int = 0
    seen: float = field(default_factory=time.monotonic)

    @property
    def present(self) -> bool:
        return self.watching > 0 or time.monotonic() - self.seen < GRACE_S


@dataclass(eq=False)
class _Call:
    id: str
    root: str
    session_id: str
    host: _Host
    kind: Kind
    name: str
    body: Mapping[str, Any]
    created_at: str
    taken: bool = False
    answer: ScriptAnswer | None = None
    done: threading.Event = field(default_factory=threading.Event)

    def wire(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "kind": self.kind,
            "name": self.name,
            "created_at": self.created_at,
            **self.body,
        }


class ScriptCalls:
    """The registry on ``app.state.script_calls``. Methods may be called from any thread,
    except :meth:`watch`, which belongs to the server's event loop."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._lock = threading.Lock()
        self._hosts: dict[str, _Host] = {}
        #: The script that last left each conversation: its watch may still be on its way.
        self._left: dict[str, str] = {}
        self._calls: dict[str, _Call] = {}

    # -- the server's side: make a call ------------------------------------- #

    def online(self, session_id: str) -> bool:
        """Whether a script answers for ``session_id``'s conversation."""

        return bool(self.view(session_id)["online"])

    def call(
        self,
        session_id: str,
        kind: Kind,
        name: str,
        body: Mapping[str, Any],
        *,
        timeout_s: float | None = None,
        stopped: threading.Event | None = None,
    ) -> ScriptAnswer:
        """Have the script run its function ``name``; blocks the calling thread.

        Raises:
            ScriptOffline: No script answers, or it left before it did.
            ScriptCallStopped: ``stopped`` was set meanwhile.
            ScriptCallTimeout: ``timeout_s`` passed.
        """

        root = self._root(session_id)
        with self._lock:
            host = self._hosts.get(root)
            if host is None or not host.present:
                raise ScriptOffline
            if host.loop_thread == threading.get_ident():
                # Waiting on the event loop would block the very request that answers.
                raise RuntimeError(f"{kind} {name!r} of a script was called on the event loop")
            call = _Call(
                id=f"scall_{uuid.uuid4().hex[:16]}",
                root=root,
                session_id=session_id,
                host=host,
                kind=kind,
                name=name,
                body=body,
                created_at=datetime.now(UTC).isoformat(),
            )
            self._calls[call.id] = call
        self._wake(host)
        self._publish("script.call.requested", call)
        try:
            return self._wait(call, timeout_s, stopped)
        finally:
            with self._lock:
                self._calls.pop(call.id, None)
            self._wake(host)  # a call it still runs is withdrawn
            self._publish("script.call.resolved", call, answered=call.done.is_set())

    def _wait(
        self, call: _Call, timeout_s: float | None, stopped: threading.Event | None
    ) -> ScriptAnswer:
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        while not call.done.wait(_CHECK_S):
            if stopped is not None and stopped.is_set():
                raise ScriptCallStopped
            with self._lock:
                here = self._hosts.get(call.root) is call.host and call.host.present
            if not here:
                raise ScriptOffline(started=call.taken)
            if deadline is not None and time.monotonic() > deadline:
                raise ScriptCallTimeout
        assert call.answer is not None
        return call.answer

    # -- the script's side ---------------------------------------------------- #

    async def watch(
        self,
        session_id: str,
        host_id: str,
        *,
        attach: bool,
        holding: Sequence[str],
        wait_s: float,
        hung_up: Callable[[], Coroutine[Any, Any, None]],
    ) -> dict[str, Any] | None:
        """The calls of the conversation the script does not hold yet, and those it holds
        that nobody waits for any more. Waits up to ``wait_s`` for either.

        ``attach`` makes the script the conversation's host, in place of an earlier one.
        ``hung_up`` returns once the script closed the connection. ``None``: another script took over.
        """

        root = self._root(session_id)
        with self._lock:
            host = self._hosts.get(root)
            if host is None and self._left.get(root) == host_id:
                return None  # it said it left; a watch sent just before does not bring it back
            if host is None or (attach and host.id != host_id):
                if host is not None and host.present:
                    logger.warning("script_host_replaced session=%s host=%s", root, host.id)
                    self._wake(host)
                self._forget_dead()
                host = self._hosts[root] = _Host(
                    host_id, asyncio.get_running_loop(), threading.get_ident()
                )
                self._left.pop(root, None)
            if host.id != host_id:
                return None
            host.watching += 1
        gone = asyncio.create_task(hung_up())
        gone.add_done_callback(lambda _task: host.wake.set())
        try:
            deadline = time.monotonic() + wait_s
            while True:
                host.wake.clear()
                with self._lock:
                    if self._hosts.get(root) is not host:
                        return None
                    waiting = {c.id: c for c in self._calls.values() if c.host is host}
                    due = [call for call in waiting.values() if call.id not in holding]
                    for call in due:
                        call.taken = True
                withdrawn = [held for held in holding if held not in waiting]
                left = deadline - time.monotonic()
                if due or withdrawn or left <= 0 or self._closing() or gone.done():
                    return {"calls": [call.wire() for call in due], "withdrawn": withdrawn}
                try:
                    async with asyncio.timeout(min(left, 1.0)):
                        await host.wake.wait()
                except TimeoutError:
                    pass
        finally:
            gone.cancel()
            with self._lock:
                host.watching -= 1
                host.seen = time.monotonic()

    def answer(self, session_id: str, call_id: str, answer: ScriptAnswer) -> bool:
        """Hand ``answer`` to the thread that waits; ``False`` when nobody waits for it."""

        root = self._root(session_id)
        with self._lock:
            call = self._calls.get(call_id)
            if call is None or call.root != root or call.done.is_set():
                return False
            call.answer = answer
            call.done.set()
            return True

    def leave(self, session_id: str, host_id: str) -> bool:
        """The script stops answering; ``False`` when it is not the conversation's host."""

        root = self._root(session_id)
        with self._lock:
            host = self._hosts.get(root)
            if host is None or host.id != host_id:
                return False
            del self._hosts[root]
            self._left[root] = host_id
            while len(self._left) > _LEFT_KEPT:  # the oldest have long had their last watch
                del self._left[next(iter(self._left))]
        self._wake(host)
        return True

    def view(self, session_id: str) -> dict[str, Any]:
        """Whether a script answers for the conversation, and the calls that wait."""

        root = self._root(session_id)
        with self._lock:
            host = self._hosts.get(root)
            calls = [call.wire() for call in self._calls.values() if call.root == root]
            return {"online": host is not None and host.present, "calls": calls}

    # -- pieces ---------------------------------------------------------------- #

    def _root(self, session_id: str) -> str:
        from clio_agent.gact.permission_delivery import attended_session_id  # noqa: PLC0415

        return attended_session_id(self.app, session_id)

    def _forget_dead(self) -> None:
        """Drop hosts whose script went without a word a while ago."""

        now = time.monotonic()
        for root, host in list(self._hosts.items()):
            if not host.watching and now - host.seen > _FORGET_S:
                del self._hosts[root]

    def _closing(self) -> bool:
        """Whether the server is stopping, which would wait for an open watch."""

        return bool(getattr(getattr(self.app.state, "uvicorn_server", None), "should_exit", False))

    @staticmethod
    def _wake(host: _Host) -> None:
        try:
            host.loop.call_soon_threadsafe(host.wake.set)
        except RuntimeError:  # the loop closed with the server
            logger.debug("script host %s has no event loop any more", host.id)

    def _publish(self, event_type: str, call: _Call, **more: Any) -> None:
        """Say it on the conversation's stream. A hook's calls are in the hook audit."""

        bus = getattr(self.app.state, "bus", None)
        if bus is None or call.kind != "tool":
            return
        payload = {
            "session_id": call.session_id,
            "script_call_id": call.id,
            "name": call.name,
            **more,
        }
        for target in {call.root, call.session_id}:
            bus.publish(Event(type=event_type, session_id=target, payload=dict(payload)))


def script_calls(app: Any) -> ScriptCalls:
    """The app's registry (the routes make it)."""

    found: ScriptCalls = app.state.script_calls
    return found


__all__ = [
    "GRACE_S",
    "ScriptAnswer",
    "ScriptCallError",
    "ScriptCallStopped",
    "ScriptCallTimeout",
    "ScriptCalls",
    "ScriptOffline",
    "script_calls",
]
