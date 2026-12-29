"""Give one fx its sign-in and CLIO's MCP server, both asked of the ACP client.

fx runs two private helpers, which reach this process over a socket in fx's own home. One
is its command auth, which reads a JSON object from the helper's stdout: the engine, not
this process, makes every upstream HTTP request. The other is a stdio MCP server whose
requests go to the client as ``mcp/message``. This runs next to fx, inside the guest too.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import socket
import struct
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from acp import RequestError
    from acp.interfaces import Client
    from acp.schema import AcpMcpServer, McpServerStdio

#: CLIO's MCP server, the only one an ACP client can offer over the connection itself.
MCP_SERVER = "clio-bridge"

_HELPER = """import os, socket, sys
os.chdir(os.environ["FX_HOME"])
with socket.socket(socket.AF_UNIX) as s:
    s.settimeout(25)
    s.connect(os.environ["CLIO_CODER_PROVIDER_SOCKET"])
    data = s.makefile("rb").read(16385)
    if not 0 < len(data) <= 16384:
        sys.exit(1)
    sys.stdout.buffer.write(data)
"""
_LINE_LIMIT = 16 * 1024 * 1024
#: How long a helper may be ahead of the ``model.start`` that fx wrote before launching it.
_MODEL_START_S = 2.0
_MCP = """import os, select, socket, sys
os.chdir(sys.argv[1])
with socket.socket(socket.AF_UNIX) as s:
    s.connect(sys.argv[2])
    while True:
        for source in select.select([0, s], [], [])[0]:
            block = os.read(0, 65536) if source == 0 else s.recv(65536)
            if not block:
                sys.exit(0)
            if source == 0:
                s.sendall(block)
            else:
                sys.stdout.buffer.write(block)
                sys.stdout.buffer.flush()
"""


def helper_command(*, guest: bool) -> list[str]:
    """No secret or executable from the workspace appears in the command."""
    return ["/usr/bin/python3" if guest else sys.executable, "-I", "-S", "-c", _HELPER]


def _is_helper(peer: socket.socket, engine: int, command: list[str]) -> bool:
    """Require the OS-identified caller to be the pinned engine's own helper."""
    if sys.platform == "darwin":
        import psutil  # noqa: PLC0415

        # Darwin: SOL_LOCAL / LOCAL_PEERPID.
        pid = peer.getsockopt(0, 2)
        try:
            process = psutil.Process(pid)
            # Framework Python re-execs Python.app, replacing argv[0] and the
            # venv launcher. Compare the actual interpreter with this supervisor.
            interpreter = Path(psutil.Process().exe())
            argv = process.cmdline()
            return (
                process.ppid() == engine
                and argv[1:] == command[1:]
                and interpreter.samefile(process.exe())
                and (interpreter.samefile(argv[0]) or Path(command[0]).samefile(argv[0]))
            )
        except psutil.Error:
            return False
    if sys.platform != "linux":
        return False
    pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    proc = Path("/proc") / str(pid)
    return (
        uid == os.getuid()
        and int((proc / "stat").read_text().rsplit(")", 1)[1].split()[1]) == engine
        and (proc / "cmdline").read_bytes() == b"\0".join(map(os.fsencode, command)) + b"\0"
        and (proc / "exe").samefile(command[0])
    )


def _connection(home: Path, expected: str) -> list[str]:
    """Refuse a worker-written change to the endpoint, helper or configured model."""
    settings = json.loads((home / "settings.json").read_bytes())
    entry = settings["providers"]["clio_direct"]
    if hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest() != expected:
        raise RuntimeError("Coding provider configuration changed")
    return entry["auth"]["command"]


class EngineAccess:
    """What one engine asks of the client through its helpers.

    ``client`` is the ACP client, which holds the sign-in and the MCP server; it is set once
    it is connected.

    Args:
        home: The engine's private folder.
        expected: The digest of the provider settings a sign-in is for, empty without one.
    """

    def __init__(self, home: Path, expected: str) -> None:
        self.client: Client
        self._home = home.resolve()
        self._expected = expected
        if expected:
            _connection(self._home, expected)
        self.session = ""
        self.failure = "helper_not_connected"
        self._calls: set[tuple[str, int]] = set()
        self._calling = asyncio.Event()
        self._address = f".auth-{uuid4().hex}"
        self._listener = socket.socket(socket.AF_UNIX)
        self._mcp = [
            *(sys.executable, "-I", "-S", "-c", _MCP),
            *(str(self._home), self._address),
        ]

    def __enter__(self) -> EngineAccess:
        # The address is relative to the private home: macOS allows about 100 characters.
        workspace = os.getcwd()
        os.chdir(self._home)
        try:
            self._listener.bind(self._address)
        except BaseException:
            self._listener.close()
            raise
        finally:
            os.chdir(workspace)
        self._listener.listen()
        self._listener.setblocking(False)
        return self

    def __exit__(self, *_exc: object) -> None:
        self._listener.close()
        (self._home / self._address).unlink(missing_ok=True)

    @property
    def env(self) -> dict[str, str]:
        """What the helpers need to find this process."""
        return {"CLIO_CODER_PROVIDER_SOCKET": self._address}

    def mcp_server(self, server: AcpMcpServer) -> McpServerStdio:
        """The same server as fx can start it: a helper that speaks for this process."""
        from acp.schema import McpServerStdio  # noqa: PLC0415 - loads the whole SDK

        if server.server_id != MCP_SERVER:
            raise RuntimeError("Unexpected ACP MCP server")
        command, *args = self._mcp
        return McpServerStdio(
            name=server.name, command=command, args=args, env=[], field_meta=server.field_meta
        )

    def hook(self, frame: Mapping[str, Any]) -> None:
        """Follow the engine's model calls: a sign-in is given to a running call alone."""
        if frame["type"] == "turn.start":
            self.failure = "helper_not_connected"
        if frame["type"] not in ("model.start", "model.end"):
            return
        call = (frame["executionId"], frame["data"]["modelCallId"])
        if frame["type"] == "model.start":
            self._calls.add(call)
            self._calling.set()
        else:
            self._calls.discard(call)
            if not self._calls:
                self._calling.clear()

    def explain(self, error: RequestError) -> RequestError:
        """Say why the engine got no sign-in, which it does not know itself."""
        from acp import RequestError  # noqa: PLC0415 - loads the whole SDK

        if str(error) != "ConfiguredCommandAuthFailed":
            return error
        return RequestError(
            error.code,
            f"Coding provider sign-in failed: {self.failure}",
            {"reason": self.failure, "cause": str(error)},
        )

    async def serve(self, engine: int) -> None:
        """Answer the helpers of the engine with process ID ``engine`` until cancelled."""
        loop = asyncio.get_running_loop()
        async with asyncio.TaskGroup() as helpers:
            while True:
                peer, _ = await loop.sock_accept(self._listener)
                peer.setblocking(False)
                helpers.create_task(self._helper(peer, engine))

    async def _helper(self, peer: socket.socket, engine: int) -> None:
        with peer:
            try:
                if _is_helper(peer, engine, self._mcp):
                    await self._serve_mcp(peer)
                    return
                if not self._expected or not _is_helper(
                    peer, engine, _connection(self._home, self._expected)
                ):
                    self.failure = "helper_identity_refused"
                    return
            except OSError:
                self.failure = "helper_inspection_failed"
                return
            await self._sign_in(peer)

    async def _sign_in(self, peer: socket.socket) -> None:
        from acp import RequestError  # noqa: PLC0415 - loads the whole SDK

        # fx writes model.start before it launches the helper, on a pipe read elsewhere.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._calling.wait(), _MODEL_START_S)
        if not self._calls:
            self.failure = "model_call_inactive"
            return
        self.failure = "sign_in_pending"
        active = self._calls.copy()
        try:
            grant = await self.client.ext_method("clio/authorize", {})
        except RequestError:
            self.failure = "sign_in_refused"
            return
        if self._calls.isdisjoint(active):
            self.failure = "model_call_ended"
            return
        # fx refreshes 60s early. This grant serves one request only.
        answer = {**grant, "expires_at": int(time.time()) + 30}
        try:
            await asyncio.get_running_loop().sock_sendall(peer, json.dumps(answer).encode())
        except (BrokenPipeError, ConnectionResetError):
            # Cancellation retires a helper while the vault is refreshing.
            self.failure = "helper_disconnected"
            return
        self.failure = "grant_sent_to_helper"

    async def _serve_mcp(self, peer: socket.socket) -> None:
        """Speak MCP to the engine for the client's server, which keeps no state of ours."""
        reader, writer = await asyncio.open_unix_connection(sock=peer, limit=_LINE_LIMIT)
        try:
            async with asyncio.TaskGroup() as requests:
                while line := await reader.readline():
                    request = json.loads(line)
                    if "id" in request:  # the server is stateless: a notification says nothing
                        requests.create_task(self._ask_mcp(request, writer))
        except* (BrokenPipeError, ConnectionResetError):
            pass  # fx may close the server on cancellation or rewind.
        finally:
            writer.close()

    async def _ask_mcp(self, request: Mapping[str, Any], writer: asyncio.StreamWriter) -> None:
        from acp import RequestError  # noqa: PLC0415 - loads the whole SDK

        try:
            answer = await self.client.mcp_message(
                server_id=MCP_SERVER,
                request_id=uuid4().hex,
                method=request["method"],
                params=request.get("params"),
                session_id=self.session or None,
            )
            outcome = answer.model_dump(mode="json", by_alias=True, exclude_unset=True)
        except RequestError as exc:
            outcome = {"error": exc.to_error_obj()}
        reply = {"jsonrpc": "2.0", "id": request["id"], **outcome}
        writer.write(json.dumps(reply).encode() + b"\n")
        await writer.drain()
