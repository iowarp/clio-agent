"""Run next to fx, including inside the guest. Only sign-in travels over ACP.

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
            return (
                process.ppid() == engine
                and process.cmdline() == command
                and Path(process.exe()).samefile(command[0])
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
    pending: dict[str, socket.socket] = {}
    with selectors.DefaultSelector() as selector:
        selector.register(engine.stdout, selectors.EVENT_READ, bytearray())
        selector.register(sys.stdin.buffer, selectors.EVENT_READ, bytearray())
        selector.register(listener, selectors.EVENT_READ)
        try:
            while True:
                for key, _ in selector.select():
                    if key.fileobj is listener:
                        peer, _ = listener.accept()
                        try:
                            if not _is_helper(peer, engine.pid, _connection(expected)):
                                peer.close()
                                continue
                        except OSError:
                            peer.close()
                            continue
                        identity = _PREFIX + uuid4().hex
                        pending[identity] = peer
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
                        if key.fileobj is engine.stdout:
                            if frame.get("method") == "_clio/authorize" or identity.startswith(
                                _PREFIX
                            ):
                                raise RuntimeError("Unexpected private provider request")
                            sys.stdout.buffer.write(line)
                            sys.stdout.buffer.flush()
                        elif identity.startswith(_PREFIX):
                            with pending.pop(identity) as peer:
                                if "result" in frame:
                                    # fx refreshes 60s early. This grant serves one request only.
                                    result = frame["result"]
                                    result["expires_at"] = int(time.time()) + 30
                                    try:
                                        peer.sendall(json.dumps(result).encode())
                                    except (BrokenPipeError, ConnectionResetError):
                                        # Cancellation retires a helper while the vault is refreshing.
                                        continue
                        else:
                            engine.stdin.write(line)
                            engine.stdin.flush()
        finally:
            for peer in pending.values():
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
    expected = os.environ.pop("CLIO_CODER_PROVIDER_CONFIG")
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
