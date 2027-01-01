"""The server side of a fenced server's loopback publishing (stdlib only, run by path).

CLIO starts a fenced stdio MCP server as ``python -I fence_loopback_agent.py -- <argv>``.
On Windows it runs inside Codex's native MXC container, which drops connections from the
host to the container's loopback listeners; on Linux it runs outside, around the fenced argv,
since the fence's network namespace cannot reach the host's loopback (there CLIO dials the
server's listeners itself, by joining that namespace, and never sends ``DIAL``). This agent
runs the server with its stdio piped through, and
keeps one connection out to CLIO's publisher (``CLIO_FENCE_LOOPBACK=<port>:<token>``):

* when the server writes a loopback address (``127.0.0.1:<port>``, ``localhost:<port>`` or
  ``[::1]:<port>``), the agent asks CLIO to publish that port. CLIO does so only when the
  server listens on it: in this launch (its process tree, or its AppContainer), or in a fence
  another launch of the same server had. The address, bare or in a URL, becomes
  ``127.0.0.1:<host port>``: the socket CLIO bound for it, and never an address another
  program may hold (:meth:`Control.outbound`). Host ports CLIO sends back are rewritten the
  other way, so the server keeps seeing its own ports;
* when CLIO asks it to dial one of those listeners, the agent connects to it from inside the
  container, opens a second connection out to CLIO and splices the two;
* when CLIO closes a published port for good (the server's listener on it closed and was not
  bound again in time), the agent forgets it, so a later mention is published afresh;
* when CLIO could not publish a port (it answers ``ERR``), or the connection to CLIO is gone,
  the address never goes out silently: it becomes CLIO's notice page for it when CLIO opened
  one, and CLIO's words saying why are added where MCP shows the message's text (a tool
  result's ``content``, an elicitation's ``message``) and written to stderr.

Nothing here listens. Without the publisher variable the server runs as before, unchanged.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

VARIABLE = "CLIO_FENCE_LOOPBACK"
#: How the MXC fence's loopback works, stamped on its sandbox state (and so its records).
#: Inside it WMI refuses to start processes, and a job breakaway still leaves the child in the
#: fence's job, so a "detached" child lives while its server's launch does and ends with it.
MXC_LOOPBACK_DETAILS = {
    "host_loopback": "direct",
    "detached_children": "terminated",
    "inbound_loopback": "published",
}
_ADDRESS = re.compile(
    rb"(?P<url>://)?(?P<host>127\.0\.0\.1|localhost|\[::1\]):(?P<port>\d{1,5})(?!\d)"
)
#: CLIO answers every ``PUB`` once it has looked for the listener (for up to two seconds
#: while it starts), with the mapping, ``NONE`` or the error; or its connection ends. The
#: agent waits for that, never for a clock: a slow publish is still a publish.
_NEGATIVE_S = 5.0
_DIAL_S = 5.0
_LAST_LINES_S = 2.0


@dataclass(frozen=True)
class Failed:
    """CLIO could not publish a port: its notice page's host port (0: none), and why."""

    notice: int
    reason: str


class Control:
    """The connection out to CLIO's publisher, and the ports it has published."""

    def __init__(self, port: int, token: str) -> None:
        self.port = port
        self.token = token
        self.lock = threading.Lock()
        self.answered = threading.Condition()
        #: server port -> (host port on 127.0.0.1, whether [::1] has the same port)
        self.outward: dict[int, tuple[int, bool]] = {}
        self.inward: dict[int, int] = {}
        self.refused: dict[int, float] = {}
        self.failed: dict[int, tuple[float, Failed]] = {}
        #: Why the connection to CLIO ended ("" while it is open).
        self.closed = ""
        self._failures: dict[str, Failed] = {}
        self.sock: socket.socket | None = None
        try:
            self.sock = socket.create_connection(("127.0.0.1", port), timeout=_DIAL_S)
        except OSError as exc:
            self._close(f"CLIO's loopback publisher could not be reached ({exc})")
            return
        self.sock.settimeout(None)
        if self.send(f"HELLO {token} {os.getpid()}"):
            threading.Thread(target=self._read, name="loopback-control", daemon=True).start()

    def send(self, line: str) -> bool:
        """Send ``line`` to CLIO; ``False`` once the connection is gone (:attr:`closed`)."""

        if self.sock is None or self.closed:
            return False
        try:
            with self.lock:
                self.sock.sendall(line.encode("ascii") + b"\n")
        except OSError as exc:
            self._close(f"the connection to CLIO's loopback publisher failed ({exc})")
            return False
        return True

    def _close(self, reason: str) -> None:
        with self.answered:
            if self.closed:
                return
            self.closed = reason
            self.answered.notify_all()
        print(f"CLIO loopback publishing unavailable: {reason}", file=sys.stderr, flush=True)

    def _read(self) -> None:
        assert self.sock is not None
        reason = "CLIO's loopback publisher closed its connection"
        try:
            with self.sock.makefile("rb") as lines:
                for raw in lines:
                    parts = raw.decode("ascii", "replace").split()
                    if parts and parts[0] == "REFUSED":
                        reason = "CLIO's loopback publisher refused this server: " + " ".join(
                            parts[1:]
                        )
                    else:
                        self._answer(parts)
        except OSError as exc:
            reason = f"the connection to CLIO's loopback publisher failed ({exc})"
        self._close(reason)

    def _answer(self, parts: list[str]) -> None:
        if len(parts) == 4 and parts[0] == "MAP":
            with self.answered:
                port, host_port = int(parts[1]), int(parts[2])
                self.outward[port] = (host_port, parts[3] == "1")
                self.inward[host_port] = port
                self.answered.notify_all()
        elif len(parts) == 2 and parts[0] == "NONE":
            with self.answered:
                self.refused[int(parts[1])] = time.monotonic()
                self.answered.notify_all()
        elif len(parts) >= 3 and parts[0] == "ERR" and (parts[1] + parts[2]).isdigit():
            failed = Failed(int(parts[2]), " ".join(parts[3:]) or "no reason given")
            with self.answered:
                self.failed[int(parts[1])] = (time.monotonic(), failed)
                self.answered.notify_all()
        elif len(parts) == 3 and parts[0] == "DROP" and (parts[1] + parts[2]).isdigit():
            self._forget(int(parts[1]), int(parts[2]))
        elif len(parts) == 4 and parts[0] == "DIAL":
            threading.Thread(
                target=self._dial, args=(parts[1], parts[2], int(parts[3])), daemon=True
            ).start()

    def _forget(self, port: int, host_port: int) -> None:
        """Drop ``port``'s publication on ``host_port``, which CLIO has closed.

        The port's listener closed and was not bound again in time, so the next mention of it
        asks CLIO to publish it afresh.
        """

        with self.answered:
            if self.outward.get(port, (None,))[0] == host_port:
                del self.outward[port]
            if self.inward.get(host_port) == port:
                del self.inward[host_port]

    def published(self, port: int) -> tuple[int, bool] | Failed | None:
        """How the host reaches ``port``, asking CLIO to publish it first if needed.

        ``None``: the server does not listen on it, so the address is not the fence's.
        """

        with self.answered:
            if port in self.outward:
                return self.outward[port]
            now = time.monotonic()
            refused = self.refused.get(port)
            if refused is not None and now - refused < _NEGATIVE_S:
                return None
            failed = self.failed.get(port)
            if failed is not None and now - failed[0] < _NEGATIVE_S:
                return failed[1]
            self.refused.pop(port, None)
            self.failed.pop(port, None)
        if not self.send(f"PUB {port}"):
            return Failed(0, self.closed)
        with self.answered:
            while not (
                port in self.outward or port in self.refused or port in self.failed or self.closed
            ):
                self.answered.wait()
            if port in self.outward:
                return self.outward[port]
            if port in self.failed:
                return self.failed[port][1]
            return None if port in self.refused else Failed(0, self.closed)

    def _outbound(
        self, url: bool, host: bytes, port: int, failures: dict[str, Failed]
    ) -> bytes | None:
        del url
        published = self.published(port)
        if published is None:
            return None
        if isinstance(published, Failed):
            failures[f"{host.decode('ascii')}:{port}"] = published
            return b"127.0.0.1:%d" % published.notice if published.notice else None
        host_port, same = published
        if host_port == port and (host == b"127.0.0.1" or same):
            return None
        return b"127.0.0.1:%d" % host_port

    def outbound(self, url: bool, host: bytes, port: int) -> bytes | None:
        """The address the host uses for the server's ``host:port``, or ``None`` to keep it.

        It is ``127.0.0.1:<host port>``, the socket CLIO bound for it. The server's own
        address is kept only when CLIO holds it on the host too (Linux, when the host had
        the port free): ``localhost`` or ``[::1]`` only when CLIO also holds ``[::1]`` there.
        ``localhost:<port>`` is never given out otherwise: CLIO's ``[::1]:<port>`` is only
        one of its two addresses, and ``127.0.0.1:<port>`` is the server's own in-fence
        listener, which the host cannot reach, or another program's socket.

        When CLIO could not publish it, it is CLIO's notice page saying so, or (with no
        page) kept; either way :meth:`outgoing` adds why to the message.
        """

        return self._outbound(url, host, port, self._failures)

    def outgoing(self, line: bytes) -> bytes:
        """A line of the server's stdout as the host sees it."""

        failures: dict[str, Failed] = {}
        line = rewrite(line, lambda url, host, port: self._outbound(url, host, port, failures))
        if not failures:
            return line
        notes = [failure_note(address, failed) for address, failed in failures.items()]
        for note in notes:
            with contextlib.suppress(OSError, ValueError):
                print(note, file=sys.stderr, flush=True)
        return annotate(line, notes)

    def outgoing_stderr(self, line: bytes) -> bytes:
        """A line of the server's stderr as the host sees it."""

        failures: dict[str, Failed] = {}
        line = rewrite(line, lambda url, host, port: self._outbound(url, host, port, failures))
        if not failures:
            return line
        notes = [failure_note(address, failed) for address, failed in failures.items()]
        suffix = ("" if line.endswith(b"\n") else "\n") + "\n".join(notes) + "\n"
        return line + suffix.encode("utf-8")

    def inbound(self, url: bool, host: bytes, port: int) -> bytes | None:
        """The server's own address for a host port CLIO sends back, or ``None`` to keep it."""

        del url
        original = self.inward.get(port)
        return None if original is None or host == b"[::1]" else b"%s:%d" % (host, original)

    def _dial(self, ident: str, host: str, port: int) -> None:
        try:
            inner = socket.create_connection((host, port), timeout=_DIAL_S)
        except OSError:
            self.send(f"FAIL {ident}")
            return
        try:
            outer = socket.create_connection(("127.0.0.1", self.port), timeout=_DIAL_S)
            outer.sendall(f"DATA {self.token} {ident}\n".encode("ascii"))
        except OSError:
            inner.close()
            self.send(f"FAIL {ident}")
            return
        inner.settimeout(None)
        outer.settimeout(None)
        splice(inner, outer)


def splice(first: socket.socket, second: socket.socket) -> None:
    """Copy both ways until each side has finished, then close both."""

    def copy(source: socket.socket, sink: socket.socket) -> None:
        with contextlib.suppress(OSError):  # either side closing ends this direction
            while chunk := source.recv(65536):
                sink.sendall(chunk)
        with contextlib.suppress(OSError):
            sink.shutdown(socket.SHUT_WR)

    other = threading.Thread(target=copy, args=(second, first), daemon=True)
    other.start()
    copy(first, second)
    other.join()
    first.close()
    second.close()


def rewrite(line: bytes, lookup) -> bytes:
    """``line`` with each loopback address that ``lookup(url, host, port)`` replaces."""

    def swap(match: re.Match[bytes]) -> bytes:
        url = match.group("url") is not None
        before = line[match.start() - 1 : match.start()] if match.start() else b""
        port = int(match.group("port"))
        if (not url and before and (before.isalnum() or before in b"._-")) or not (
            0 < port < 65536
        ):
            return match.group(0)
        mapped = lookup(url, match.group("host"), port)
        if mapped is None:
            return match.group(0)
        return (b"://" if url else b"") + mapped

    return _ADDRESS.sub(swap, line)


def failure_note(address: str, failed: Failed) -> str:
    """CLIO's words for the server's ``address`` it could not publish."""

    text = (
        f"CLIO could not publish this server's local address {address} to this computer, "
        f"so it cannot be opened from here: {failed.reason}."
    )
    if failed.notice:
        text += (
            f" The address given here instead, http://127.0.0.1:{failed.notice}/, is CLIO's "
            "page explaining this, not the server's."
        )
    return text


def annotate(line: bytes, notes: list[str]) -> bytes:
    """``line`` (one JSON-RPC message) with ``notes`` added where MCP shows its text.

    That is a result's ``content`` (a tool result, a task's result) or an elicitation's
    ``message``. Any other line is returned unchanged; the notes still reach stderr.
    """

    try:
        message = json.loads(line)
    except ValueError:
        return line
    if not isinstance(message, dict):
        return line
    text = "\n".join(notes)
    result = message.get("result")
    params = message.get("params")
    if isinstance(result, dict) and isinstance(result.get("content"), list):
        result["content"].append({"type": "text", "text": text})
    elif (
        message.get("method") == "elicitation/create"
        and isinstance(params, dict)
        and isinstance(params.get("message"), str)
    ):
        params["message"] += "\n\n" + text
    else:
        return line
    ending = line[len(line.rstrip(b"\r\n")) :]
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode() + ending


def _pump(source, sink, transform, *, close_sink: bool = True) -> None:
    with contextlib.suppress(OSError, ValueError):  # the other end closed its stream
        while line := source.readline():
            sink.write(transform(line))
            sink.flush()
    if close_sink:
        with contextlib.suppress(OSError):
            sink.close()


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "--" or len(argv) < 2:
        print("usage: fence_loopback_agent.py -- command [args...]", file=sys.stderr)
        return 2
    command = argv[1:]
    setting = os.environ.pop(VARIABLE, "")
    port, _, token = setting.partition(":")
    if not (port.isdigit() and token):
        return subprocess.call(command)
    # Even when CLIO cannot be reached the output is read: its fenced addresses then say so.
    control = Control(int(port), token)
    server = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    threading.Thread(
        target=_pump,
        args=(sys.stdin.buffer, server.stdin, lambda line: rewrite(line, control.inbound)),
        daemon=True,
    ).start()
    at_work = threading.Event()  # a line waits for CLIO's answer about an address in it

    def told(line: bytes) -> bytes:
        at_work.set()
        try:
            return control.outgoing_stderr(line)
        finally:
            at_work.clear()

    err_thread = threading.Thread(
        target=_pump,
        args=(server.stderr, sys.stderr.buffer, told),
        kwargs={"close_sink": False},
        daemon=True,
    )
    err_thread.start()
    _pump(server.stdout, sys.stdout.buffer, control.outgoing)
    # Its last lines, but not for as long as a program it left running holds the stream open.
    until = time.monotonic() + _LAST_LINES_S
    while err_thread.is_alive() and time.monotonic() < until:
        err_thread.join(timeout=0.05)
        if at_work.is_set():
            until = time.monotonic() + _LAST_LINES_S
    code = server.wait()
    # The thread that reads for the server still waits for input, and Python cannot end in order
    # while it does: it would say so in place of the server's own last words.
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(OSError, ValueError):
            stream.flush()
    os._exit(code if code < 2**31 else code - 2**32)  # Windows' are unsigned


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
