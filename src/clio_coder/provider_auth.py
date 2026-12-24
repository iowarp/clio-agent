"""Run next to fx, including inside the guest. Carry sign-in and scoped MCP over ACP.

The pinned engine's command auth reads a JSON object from a private helper's
stdout. The engine, not this process, makes every upstream HTTP request.
"""

from __future__ import annotations

import hashlib
import json
import os
import selectors
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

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
_PREFIX = "clio-auth-"
_MCP_PREFIX = "clio-mcp-"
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


def _connection(expected: str) -> list[str]:
    """Refuse a worker-written change to the endpoint, helper or configured model."""
    settings = json.loads(Path("settings.json").read_bytes())
    entry = settings["providers"]["clio_direct"]
    if hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest() != expected:
        raise RuntimeError("Coding provider configuration changed")
    return entry["auth"]["command"]


def _serve(engine: subprocess.Popen[bytes], listener: socket.socket, expected: str) -> None:
    assert engine.stdin and engine.stdout
    pending: dict[str, tuple[socket.socket, set[tuple[str, int]]]] = {}
    calls: set[tuple[str, int]] = set()
    auth_failure = "helper_not_connected"
    mcp_command = [sys.executable, "-I", "-S", "-c", _MCP, os.getcwd(), listener.getsockname()]
    mcp_pending: dict[str, tuple[socket.socket, str | int]] = {}
    servers: set[socket.socket] = set()
    with selectors.DefaultSelector() as selector:
        selector.register(engine.stdout, selectors.EVENT_READ, bytearray())
        selector.register(sys.stdin.buffer, selectors.EVENT_READ, bytearray())
        selector.register(listener, selectors.EVENT_READ)
        try:
            while True:
                ready = selector.select()
                # fx writes model.start before launching its helper. Drain earlier frames
                # first when the pipe and the socket become readable together.
                reading_engine = any(key.fileobj is engine.stdout for key, _ in ready)
                for key, _ in ready:
                    if key.fileobj is listener:
                        if reading_engine:
                            continue
                        peer, _ = listener.accept()
                        try:
                            if _is_helper(peer, engine.pid, mcp_command):
                                servers.add(peer)
                                selector.register(peer, selectors.EVENT_READ, bytearray())
                                continue
                            if not expected or not _is_helper(
                                peer, engine.pid, _connection(expected)
                            ):
                                auth_failure = "helper_identity_refused"
                                peer.close()
                                continue
                            if not calls:
                                auth_failure = "model_call_inactive"
                                peer.close()
                                continue
                        except OSError:
                            auth_failure = "helper_inspection_failed"
                            peer.close()
                            continue
                        identity = _PREFIX + uuid4().hex
                        auth_failure = "sign_in_pending"
                        pending[identity] = (peer, calls.copy())
                        print(
                            json.dumps(
                                {
                                    "jsonrpc": "2.0",
                                    "id": identity,
                                    "method": "_clio/authorize",
                                    "params": {},
                                }
                            ),
                            flush=True,
                        )
                        continue
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        if isinstance(key.fileobj, socket.socket):
                            selector.unregister(key.fileobj)
                            servers.remove(key.fileobj)
                            key.fileobj.close()
                            continue
                        return
                    buf = key.data
                    buf.extend(chunk)
                    if len(buf) > 16 * 1024 * 1024:
                        raise RuntimeError("Oversized coding frame")
                    while b"\n" in buf:
                        end = buf.index(b"\n") + 1
                        line = bytes(buf[:end])
                        del buf[:end]
                        frame = json.loads(line)
                        identity = str(frame.get("id", ""))
                        if isinstance(key.fileobj, socket.socket):
                            if "id" not in frame:
                                # The host's stateless server has no initialization state to advance.
                                continue
                            identity = _MCP_PREFIX + uuid4().hex
                            mcp_pending[identity] = (key.fileobj, frame["id"])
                            print(
                                json.dumps(
                                    {
                                        "jsonrpc": "2.0",
                                        "id": identity,
                                        "method": "mcp/message",
                                        "params": {
                                            "serverId": "clio-bridge",
                                            "requestId": frame["id"],
                                            "method": frame["method"],
                                            "params": frame.get("params"),
                                        },
                                    }
                                ),
                                flush=True,
                            )
                        elif key.fileobj is engine.stdout:
                            if frame.get("method") in {
                                "_clio/authorize",
                                "mcp/message",
                            } or identity.startswith((_PREFIX, _MCP_PREFIX)):
                                raise RuntimeError("Unexpected private provider request")
                            if frame.get("method") == "libfx/hook":
                                hook = frame["params"]
                                if hook["type"] == "turn.start":
                                    auth_failure = "helper_not_connected"
                                if hook["type"] in ("model.start", "model.end"):
                                    call = (hook["executionId"], hook["data"]["modelCallId"])
                                    if hook["type"] == "model.start":
                                        calls.add(call)
                                    else:
                                        calls.discard(call)
                            error = frame.get("error")
                            if error and error.get("message") == "ConfiguredCommandAuthFailed":
                                error["message"] = f"Coding provider sign-in failed: {auth_failure}"
                                error["data"] = {
                                    "reason": auth_failure,
                                    "cause": "ConfiguredCommandAuthFailed",
                                }
                                line = json.dumps(frame).encode() + b"\n"
                            sys.stdout.buffer.write(line)
                            sys.stdout.buffer.flush()
                        elif identity.startswith(_MCP_PREFIX):
                            peer, request_id = mcp_pending.pop(identity)
                            if peer not in servers:
                                continue
                            outcome = (
                                frame["result"] if "result" in frame else {"error": frame["error"]}
                            )
                            reply = {"jsonrpc": "2.0", "id": request_id, **outcome}
                            try:
                                peer.sendall(json.dumps(reply).encode() + b"\n")
                            except (BrokenPipeError, ConnectionResetError):
                                # fx may close the server on cancellation or rewind.
                                continue
                        elif identity.startswith(_PREFIX):
                            peer, active = pending.pop(identity)
                            with peer:
                                if "result" not in frame:
                                    auth_failure = "sign_in_refused"
                                elif calls.isdisjoint(active):
                                    auth_failure = "model_call_ended"
                                else:
                                    # fx refreshes 60s early. This grant serves one request only.
                                    result = frame["result"]
                                    result["expires_at"] = int(time.time()) + 30
                                    try:
                                        peer.sendall(json.dumps(result).encode())
                                        auth_failure = "grant_sent_to_helper"
                                    except (BrokenPipeError, ConnectionResetError):
                                        # Cancellation retires a helper while the vault is refreshing.
                                        auth_failure = "helper_disconnected"
                                        continue
                        else:
                            if frame.get("method") in {
                                "session/new",
                                "session/load",
                                "session/resume",
                            }:
                                for server in frame["params"].get("mcpServers", []):
                                    if server.get("type") != "acp":
                                        continue
                                    if server.get("serverId") != "clio-bridge":
                                        raise RuntimeError("Unexpected ACP MCP server")
                                    del server["type"], server["serverId"]
                                    server.update(
                                        command=mcp_command[0], args=mcp_command[1:], env=[]
                                    )
                                line = json.dumps(frame).encode() + b"\n"
                            engine.stdin.write(line)
                            engine.stdin.flush()
        finally:
            for peer, _ in pending.values():
                peer.close()
            for peer in servers:
                peer.close()


def main() -> int:
    """Keep the socket relative to the private home, even on long macOS paths."""
    if sys.platform == "win32":
        raise RuntimeError("The coding engine requires a Linux or macOS host")
    if sys.argv[2:4] == ["session", "fork"]:
        # WSL checkpoints reuse the confined command, but never need credentials.
        os.execv(sys.argv[1], sys.argv[1:])
    workspace = os.getcwd()
    os.chdir(os.environ["FX_HOME"])
    expected = os.environ.pop("CLIO_CODER_PROVIDER_CONFIG", "")
    if expected:
        _connection(expected)
    address = f".auth-{uuid4().hex}"
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(address)
        try:
            listener.listen()
            with subprocess.Popen(
                sys.argv[1:],
                cwd=workspace,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                env={**os.environ, "CLIO_CODER_PROVIDER_SOCKET": address},
            ) as engine:
                try:
                    _serve(engine, listener, expected)
                finally:
                    assert engine.stdin
                    engine.stdin.close()
                    try:
                        engine.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        engine.kill()
                return engine.wait()
        finally:
            Path(address).unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
