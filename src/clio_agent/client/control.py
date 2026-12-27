"""Controlling a run that is under way: :class:`RunStream`, :class:`RunHandle`, and what
stops a run on the server when the script stops.

A :class:`Flight` is one run's control state, shared by whoever follows it (a ``for``
loop, a worker thread) and whoever stops it (``cancel()``, a timeout, the session being
closed, Ctrl-C). Stopping always happens on the server: the client asks it to cancel, and
the run ends when the server says its turn has.
"""

from __future__ import annotations

import atexit
import logging
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from clio_agent.client.errors import ClioSDKError
from clio_agent.client.session_api import StopChildren

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient
    from clio_agent.client.results import RunResult

logger = logging.getLogger("clio_agent.client")

#: Who stopped a run: the script, its timeout, Ctrl-C, or the session being closed.
StopReason = Literal["", "cancel", "timeout", "interrupt", "closed"]

#: How long a stopped run may take to settle on the server before the client stops
#: waiting and says that it is unconfirmed.
STOP_GRACE_S = 60.0


@dataclass(frozen=True)
class Context:
    """When a session compacts its conversation.

    Attributes:
        auto_compact: Compact by itself as the context window fills. Unset: the server's
            setting.
        compact_at: How full the window is when it does, from 0 to 1.
    """

    auto_compact: bool | None = None
    compact_at: float | None = None

    def __post_init__(self) -> None:
        if self.compact_at is not None and not 0 < self.compact_at <= 1:
            raise ValueError(f"compact_at is a share of the window, 0 to 1; got {self.compact_at}")


class Flight:
    """One run's control state. Every method may be called from any thread."""

    def __init__(self, client: ClioClient, session_id: str, timeout: float | None = None) -> None:
        if timeout is not None and timeout <= 0:
            raise ValueError(f"timeout must be positive seconds; got {timeout}")
        self.client = client
        self.session_id = session_id
        self.timeout = timeout
        #: The user message that started the run, once the server accepted it.
        self.message_id = ""
        #: Steering messages sent into the run.
        self.steers: list[str] = []
        #: Assistant messages in this run's current Stop-hook continuation chain.
        self.redriven_messages: list[str] = []
        #: Held while a steering message is posted and while the run's end is decided.
        self.steering = threading.Lock()
        #: Set once the message was accepted, or will not be.
        self.posted = threading.Event()
        #: Set once the run ended (or nobody follows it any more).
        self.over = threading.Event()
        self.settled = False
        self.stop_reason: StopReason = ""
        self.stop_error = ""
        self._stop_children: StopChildren = "stop"
        self._stopped_at = 0.0
        self._sending = False
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        _IN_FLIGHT.add(self)

    # -- what the follower reports ---------------------------------------- #

    def begin(self) -> None:
        """The run starts now: its timeout counts from here."""

        _watch_for_interrupt()
        if self.timeout is not None:
            self._timer = threading.Timer(self.timeout, self._time_out)
            self._timer.daemon = True
            self._timer.start()

    def submit(self, send: Callable[[], str]) -> None:
        """Send the run's message. A stop asked meanwhile reaches the turn it started."""

        with self._lock:
            self._sending = True
        message_id = send()
        with self._lock:
            self.message_id = message_id
            stopping = bool(self.stop_reason)
        self.posted.set()
        if stopping:
            self._stop_on_server()

    def leave(self, *, settled: bool) -> None:
        """Nobody follows the run any more; ``settled`` when that is because it ended."""

        self.settled = self.settled or settled
        if self._timer is not None and (settled or not self.message_id):
            self._timer.cancel()
        self.posted.set()
        self.over.set()

    # -- stopping --------------------------------------------------------- #

    @property
    def stopping(self) -> bool:
        return bool(self.stop_reason)

    @property
    def overdue(self) -> bool:
        """Whether the server has taken longer than :data:`STOP_GRACE_S` to stop it."""

        return self.stopping and time.monotonic() - self._stopped_at > STOP_GRACE_S

    def cancel(self, children: StopChildren = "stop", *, reason: StopReason = "cancel") -> None:
        """Stop the run on the server. Doing it twice, or once it ended, does nothing."""

        if children not in ("stop", "keep"):
            raise ValueError(f"children is 'stop' or 'keep'; got {children!r}")
        if not self._ask(reason, children):
            return
        try:
            self._stop_on_server()
        except BaseException:
            with self._lock:
                self.stop_reason = ""  # nothing was stopped: it can be asked again
            raise

    def _ask(self, reason: StopReason, children: StopChildren = "stop") -> bool:
        """Note that the run is to stop; whether the server has to be told now."""

        with self._lock:
            if self.settled or self.stop_reason:
                return False
            self.stop_reason = reason
            self._stop_children = children
            self._stopped_at = time.monotonic()
            return self._sending  # a message not sent yet now never is

    def _stop_on_server(self) -> None:
        self.client.sessions.cancel(self.session_id, children=self._stop_children)

    def _time_out(self) -> None:
        if not self._ask("timeout"):
            return
        try:
            self._stop_on_server()
        except (ClioSDKError, RuntimeError) as exc:  # RuntimeError: the client was closed
            self.stop_error = str(exc)
            logger.warning(
                "run in session %s ran out of time and could not be cancelled: %s",
                self.session_id,
                exc,
            )


class RunStream(Iterator[Any]):
    """A run's typed events, ending with its :class:`RunResult`.

    Iterate it once. Leaving the loop early does not stop the run; :meth:`cancel` does,
    and the loop then ends with a result whose status is ``cancelled``.
    """

    def __init__(self, flight: Flight, items: Iterator[Any]) -> None:
        self._flight = flight
        self._items = items
        #: The result, once the stream has reached it.
        self.result: RunResult | None = None
        #: Called with the result before the stream yields it, to complete it.
        self.on_result: Callable[[RunResult], None] | None = None

    def __iter__(self) -> RunStream:
        return self

    def __next__(self) -> Any:
        from clio_agent.client.results import RunResult  # noqa: PLC0415

        item = next(self._items)
        if isinstance(item, RunResult):
            if self.on_result is not None:
                self.on_result(item)
            self.result = item
        return item

    def cancel(self, *, keep_children: bool = False) -> None:
        """Stop the run on the server (from this loop or any thread).

        The subagents and background work it started stop too, unless
        ``keep_children=True``. Keep iterating: the events end with the result.
        """

        self._flight.cancel("keep" if keep_children else "stop")

    def close(self) -> None:
        """Stop following the run and release its connection. The run goes on."""

        close = getattr(self._items, "close", None)
        if close is not None:
            close()

    def finish(self) -> RunResult:
        """Read the stream to its end and return the result; Ctrl-C cancels the run."""

        try:
            for _item in self:
                pass
        except KeyboardInterrupt:
            self._flight.cancel(reason="interrupt")
            raise
        if self.result is None:
            raise RuntimeError("this run's stream was already read to its end or closed")
        return self.result


class RunHandle:
    """A run started with ``session.start()``, followed on a thread of its own."""

    def __init__(self, stream: RunStream) -> None:
        self._stream = stream
        self._error: BaseException | None = None
        self._ended = threading.Event()
        self._thread = threading.Thread(target=self._follow, name="clio-run", daemon=True)
        self._thread.start()

    def _follow(self) -> None:
        try:
            self._stream.finish()
        except BaseException as exc:  # noqa: BLE001 - re-raised by result()
            self._error = exc
        finally:
            self._ended.set()

    def done(self) -> bool:
        """Whether the run has ended, so :meth:`result` returns at once."""

        return self._ended.is_set()

    def cancel(self, *, keep_children: bool = False) -> None:
        """Stop the run on the server; :meth:`result` then returns it as ``cancelled``."""

        self._stream.cancel(keep_children=keep_children)

    def result(self, timeout: float | None = None) -> RunResult:
        """Wait for the run and return its result.

        Raises:
            TimeoutError: ``timeout`` seconds passed first. The run goes on: wait again,
                or stop it with :meth:`cancel`. (``start(timeout=...)`` limits the run
                itself.)
        """

        try:
            ended = self._ended.wait(timeout)
        except KeyboardInterrupt:
            self._stream._flight.cancel(reason="interrupt")
            raise
        if not ended:
            raise TimeoutError(
                f"the run has not ended after {timeout:g} s and is still going; call result() "
                "again to keep waiting, or cancel() to stop it"
            )
        if self._error is not None:
            raise self._error
        assert self._stream.result is not None
        return self._stream.result


# --------------------------------------------------------------------------- #
# Ctrl-C anywhere in the script
# --------------------------------------------------------------------------- #

_IN_FLIGHT: weakref.WeakSet[Flight] = weakref.WeakSet()
_watching = False


def stop_interrupted(client: ClioClient | None = None) -> None:
    """Ctrl-C ended the script: cancel its runs still going (``client``'s, or every one)."""

    for flight in list(_IN_FLIGHT):
        if flight.settled or (client is not None and flight.client is not client):
            continue
        try:
            flight.cancel(reason="interrupt")
        except (ClioSDKError, RuntimeError) as exc:  # RuntimeError: the client was closed
            logger.warning("run in session %s was not cancelled: %s", flight.session_id, exc)


def _watch_for_interrupt() -> None:
    """Have the interpreter's exit cancel runs that a Ctrl-C between two events left
    going, in a script that holds its client without a ``with`` block."""

    global _watching  # noqa: PLW0603 - one exit hook per process
    if not _watching:
        _watching = True
        atexit.register(_at_exit)


def _at_exit() -> None:
    if isinstance(getattr(sys, "last_exc", None), KeyboardInterrupt):
        stop_interrupted()


__all__ = [
    "Context",
    "Flight",
    "RunHandle",
    "RunStream",
    "StopReason",
    "stop_interrupted",
]
