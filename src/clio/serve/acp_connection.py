"""Where ACP's SDK, which is asyncio, meets this program: its two streams and its threads.

:class:`Connection` runs the SDK's agent side on a thread and an event loop of its own. The
agent's runs are on threads that block, so this is the one place where one side calls the
other: :meth:`Connection.tell` and :meth:`Connection.ask` from a thread, and
:func:`on_thread` from the loop.

:class:`_Stdio` moves bytes only; the SDK reads and writes the messages in them. The SDK's
own ``stdio_streams`` cannot be used: on Windows it looks ``sys.stdout`` up for each
message, so what the script prints would land between them, and elsewhere it makes the
streams that this program shares with its client non-blocking.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import io
import logging
import os
import socket
import sys
import threading
from collections.abc import Awaitable, Callable, Coroutine
from typing import TYPE_CHECKING, Any

from acp import run_agent
from acp.core import DEFAULT_STDIO_BUFFER_LIMIT_BYTES

if TYPE_CHECKING:
    from acp import Agent

logger = logging.getLogger("clio.serve")

#: How long what was sent last gets to reach the client when the connection ends.
_FLUSH_S = 2.0
#: How long the whole end may take before the program goes on without it.
_STOP_S = 15.0
_CHUNK = 65536


class Unanswered(Exception):
    """A request to the client ended without its answer."""


def on_thread[T](work: Callable[[], T], name: str) -> asyncio.Future[T]:
    """Run ``work`` on a thread of its own, which does not hold up the program's end.

    Cancelling what this returns stops the waiting, not the work.
    """

    done: concurrent.futures.Future[T] = concurrent.futures.Future()
    done.set_running_or_notify_cancel()

    def run() -> None:
        try:
            result = work()
        except BaseException as exc:
            done.set_exception(exc)
        else:
            done.set_result(result)

    threading.Thread(target=run, name=name, daemon=True).start()
    return asyncio.wrap_future(done)


# --------------------------------------------------------------------------- #
# the process's stdin and stdout
# --------------------------------------------------------------------------- #


class _Stdio:
    """The protocol's two streams, taken from everything else in the process.

    A thread for each copies its bytes to and from a socket that the event loop can wait
    for, which works for a pipe, a file and a terminal, on every system.
    """

    def __init__(self) -> None:
        sys.stdout.flush()
        self._kept = (os.dup(0), os.dup(1))
        # Unbuffered: a thread that is held up in one keeps no lock the program's end needs.
        self._inbound = io.FileIO(os.dup(0), "rb")
        self._outbound = io.FileIO(os.dup(1), "wb")
        nothing = os.open(os.devnull, os.O_RDONLY)
        os.dup2(nothing, 0)
        os.close(nothing)
        os.dup2(2, 1)
        self._written: asyncio.Future[None] | None = None

    async def open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        ours, copied = socket.socketpair()
        streams = await asyncio.open_connection(sock=ours, limit=DEFAULT_STDIO_BUFFER_LIMIT_BYTES)
        on_thread(lambda: self._read(copied), "clio-acp-stdin")
        self._written = on_thread(lambda: self._write(copied), "clio-acp-stdout")
        return streams

    def _read(self, copied: socket.socket) -> None:
        try:
            while data := self._inbound.read(_CHUNK):
                copied.sendall(data)
        except (OSError, ValueError):
            logger.debug("the ACP client's end closed", exc_info=True)
        with contextlib.suppress(OSError):
            copied.shutdown(socket.SHUT_WR)

    def _write(self, copied: socket.socket) -> None:
        try:
            while data := copied.recv(_CHUNK):
                while data:
                    data = data[self._outbound.write(data) :]
        except (OSError, ValueError):  # the client is gone, which ends what is read too
            logger.debug("the ACP client reads no more", exc_info=True)
        with contextlib.suppress(OSError):
            copied.shutdown(socket.SHUT_RDWR)

    async def close(self, writer: asyncio.StreamWriter) -> None:
        """Let what was sent reach the client, for a moment at most."""

        writer.close()
        if self._written is not None:
            await asyncio.wait({self._written}, timeout=_FLUSH_S)

    def restore(self) -> None:
        sys.stdout.flush()
        for number, kept in enumerate(self._kept):
            os.dup2(kept, number)
            os.close(kept)


# --------------------------------------------------------------------------- #
# the connection
# --------------------------------------------------------------------------- #


class Connection:
    """The SDK's connection to the client that started this program.

    Args:
        agent: The SDK's agent side of it.
        begin: Called on the event loop before the first message is read.
        settle: Awaited while the client can still be answered, when serving is stopped.
        left: Awaited once the connection has ended, whoever ended it.
    """

    def __init__(
        self,
        agent: Agent,
        *,
        begin: Callable[[], None],
        settle: Callable[[], Awaitable[None]],
        left: Callable[[], Awaitable[None]],
    ) -> None:
        self._agent = agent
        self._begin, self._settle, self._left = begin, settle, left
        #: Set once the connection has ended and what followed from it is done.
        self.done = threading.Event()
        self._stdio: _Stdio | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stopped = asyncio.Event()
        self._started = threading.Event()
        self._thread: threading.Thread | None = None
        #: Held to hand the loop something, so that nothing is handed to one that has ended.
        self._handing = threading.Lock()

    # -- life ------------------------------------------------------------------- #

    def start(self) -> None:
        self._stdio = _Stdio()
        self._thread = threading.Thread(target=self._run, name="clio-acp", daemon=True)
        self._thread.start()
        self._started.wait()

    def stop(self) -> None:
        """End the connection and wait until that is done, then give the streams back."""

        with self._handing:
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._stopped.set)
        if self._thread is not None:
            self._thread.join(timeout=_STOP_S)
        if self._stdio is not None:
            self._stdio.restore()
            self._stdio = None

    def _run(self) -> None:
        try:
            asyncio.run(self._serve())
        except Exception:
            logger.exception("the ACP connection failed")
        finally:
            self._started.set()
            self.done.set()

    async def _serve(self) -> None:
        assert self._stdio is not None
        reader, writer = await self._stdio.open()
        self._loop = asyncio.get_running_loop()
        self._begin()
        speaking = asyncio.create_task(run_agent(self._agent, writer, reader))
        stopped = asyncio.create_task(self._stopped.wait())
        self._started.set()
        await asyncio.wait({speaking, stopped}, return_when=asyncio.FIRST_COMPLETED)
        if not speaking.done():
            await self._settle()
            speaking.cancel()  # it closes the connection, and with it what the client asked
        stopped.cancel()
        await asyncio.wait({speaking})
        if not speaking.cancelled() and (failed := speaking.exception()) is not None:
            logger.error("the ACP connection ended with an error", exc_info=failed)
        await self._left()
        await self._stdio.close(writer)
        with self._handing:
            self._loop = None
        await asyncio.sleep(0)  # what was handed over until now begins, and is cancelled

    # -- from a thread ------------------------------------------------------------ #

    def _hand[T](self, message: Coroutine[Any, Any, T]) -> concurrent.futures.Future[T]:
        with self._handing:
            if self._loop is not None:
                return asyncio.run_coroutine_threadsafe(message, self._loop)
        message.close()
        raise ConnectionError("The client is gone")

    def tell(self, message: Coroutine[Any, Any, None]) -> None:
        """Send the client ``message``, in the order of the calls. One that is gone is told
        nothing: its leaving is dealt with where it is noticed."""

        with contextlib.suppress(ConnectionError, concurrent.futures.CancelledError):
            self._hand(message).result()

    def ask[T](
        self,
        message: Coroutine[Any, Any, T],
        seconds: float,
        open_requests: set[concurrent.futures.Future[Any]],
    ) -> T:
        """The client's answer to ``message``. While it is waited for, the request is in
        ``open_requests``: cancelling it there takes it back, which the client is told.

        Raises:
            Unanswered: It was taken back, the client failed, or it took too long.
        """

        try:
            request = self._hand(message)
            open_requests.add(request)
            try:
                return request.result(timeout=seconds)
            finally:
                open_requests.discard(request)
                request.cancel()  # nothing, once it was answered
        except TimeoutError:
            raise Unanswered(f"The person did not answer within {seconds:g} s.") from None
        except concurrent.futures.CancelledError:
            raise Unanswered("The run was stopped before an answer came.") from None
        except Exception as exc:
            logger.warning("the ACP client did not answer: %s", exc)
            raise Unanswered(f"The client could not ask the person: {exc}") from exc


__all__ = ["Connection", "Unanswered", "on_thread"]
