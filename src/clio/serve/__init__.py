"""Serve an agent to programs that are not CLIO: over A2A at an address, or over ACP.

Example:
    >>> from clio import Secret
    >>> from clio.serve import A2A, ACP
    >>> Triage.serve(A2A(port=9100, token=Secret.env("TRIAGE_TOKEN")))   # any A2A client
    >>> Triage.serve(ACP())                                              # an editor starts it

The script is the server. Behind it the agent runs as for ``Triage.run``: on the CLIO that
``on=`` names, with the settings given, which are the same for every caller.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import signal
import sys
import threading
from collections.abc import Iterator
from types import TracebackType
from typing import TYPE_CHECKING, Any, Protocol, Self

from clio import setup_check
from clio.serve.a2a import A2A, A2ASkill
from clio.serve.acp import ACP
from clio.serve.conversation import ask_caller
from clio.settings import resolve
from clio_agent.client.script_host import from_this_loop

if TYPE_CHECKING:
    from clio.agent import Agent


class _Server(Protocol):
    """What a protocol module gives: a server that is started and stopped once."""

    #: Set when it has stopped, or its only client has left.
    done: threading.Event

    @property
    def url(self) -> str: ...

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def says(self) -> str: ...


class Serving:
    """An agent being served. As a context manager, it stops serving when the block ends."""

    def __init__(self, server: _Server) -> None:
        self._server = server
        self._lock = threading.Lock()
        self._stopped = False

    @property
    def url(self) -> str:
        """The address callers use, where its agent card is; empty for ACP."""

        return self._server.url

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until it was stopped or, over ACP, its client left. Whether that happened
        within ``timeout`` seconds."""

        return self._server.done.wait(timeout)

    def stop(self) -> None:
        """Stop serving, cancelling what still runs. Doing it twice does nothing."""

        with self._lock:
            if not self._stopped:
                self._stopped = True
                self._server.stop()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.stop()


def serve(agent: Agent, over: A2A | ACP, *, block: bool = True, **settings: Any) -> Serving:
    """Serve ``agent`` until it is stopped: Ctrl-C, SIGTERM or, over ACP, its client leaves.

    Args:
        agent: The agent instance.
        over: The protocol, with where and to whom: :class:`A2A` or :class:`ACP`.
        block: ``False`` returns as soon as it serves; call ``stop()`` on what it returns.
        **settings: Settings for every caller (:data:`clio.settings.SETTINGS`).

    Returns:
        The serving, which has stopped when ``block`` is true.

    Raises:
        TypeError: ``over`` is no protocol, a setting is unknown, or the agent is an
            external one.
        ValueError: A setting's value cannot be used.
        OSError: The port is taken.
        ServerSetupError: No server, no model, or an agent the server cannot run. Over ACP
            the client is told this instead, when it asks for a session.
    """

    setup_check.stop_when_collecting(agent, settings)
    if not isinstance(over, A2A | ACP):
        raise TypeError(
            f"serve() takes how to serve the agent: A2A(port=...) or ACP(); got {over!r}"
        )
    server = over._server(agent, settings)
    banner = resolve(agent, settings).get("banner")
    shown = f"clio: serving {type(agent).__name__} " if banner is None or banner.value else ""
    if not block:
        return _started(server, shown)
    serving: Serving | None = None
    with _terminated_as_interrupted():
        try:
            serving = _started(server, shown)
            while not serving.wait(1.0):  # a wait without end hides Ctrl-C on Windows
                pass
        except KeyboardInterrupt:
            pass
        finally:
            if serving is None:
                server.stop()
            else:
                serving.stop()
    return serving or Serving(server)


def _started(server: _Server, shown: str) -> Serving:
    server.start()
    if shown:
        print(shown + server.says(), file=sys.stderr, flush=True)
    return Serving(server)


async def aserve(agent: Agent, over: A2A | ACP, **settings: Any) -> Serving:
    """:func:`serve` for async code. Cancelling it stops serving."""

    starting = from_this_loop(functools.partial(serve, agent, over, block=False, **settings))
    serving = await asyncio.to_thread(starting)
    try:
        while not serving.wait(0):
            await asyncio.sleep(0.2)
    finally:
        await asyncio.shield(asyncio.to_thread(serving.stop))
    return serving


@contextlib.contextmanager
def _terminated_as_interrupted() -> Iterator[None]:
    """Have a request to stop do what Ctrl-C does, so that what runs is cancelled before
    the end: SIGTERM, and on Windows Ctrl-Break, which is what a parent process can send
    there (a Windows SIGTERM ends the process at once and cannot be heard)."""

    if threading.current_thread() is not threading.main_thread():
        yield  # only the main thread may say what a signal does
        return
    heard = [signal.SIGTERM]
    if hasattr(signal, "SIGBREAK"):
        heard.append(signal.SIGBREAK)
    before = {number: signal.signal(number, signal.default_int_handler) for number in heard}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


__all__ = ["A2A", "ACP", "A2ASkill", "Serving", "aserve", "ask_caller", "serve"]
