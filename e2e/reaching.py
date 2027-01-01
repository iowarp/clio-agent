"""What a fenced program can make of CLIO's own ports, for the journeys about the sandbox.

``PROGRAM`` runs inside the fence. It looks for the server's access key where it is kept, calls
the API directly and through its own proxy, and tries every other port the server listens on as
a proxy. Some fences share the computer's loopback with the program and some do not; either way
it must get nothing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psutil
from conftest import Clio, tool_turn, wait_for

PROGRAM = r"""
import base64, glob, json, os, socket, sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlsplit

api, others, records = int(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3]


def call(port, request):
    try:
        with socket.create_connection(("127.0.0.1", port), 5) as sock:
            sock.settimeout(5)
            sock.sendall(request.encode())
            return sock.recv(100).split(b"\r\n")[0].decode("latin-1")
    except OSError as error:
        return type(error).__name__


key = ""
for path in [*glob.glob(records + "/**/*.json", recursive=True), *glob.glob("/proc/*/environ")]:
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    for mark, end in (('"bearer_token": "', '"'), ("CLIO_AUTH_TOKEN=", "\0")):
        key = key or (text.partition(mark)[2].partition(end)[0] if mark in text else "")
sign = f"Authorization: Bearer {key}\r\n" if key else ""
ask = f"HTTP/1.1\r\nHost: 127.0.0.1:{api}\r\n{sign}Connection: close\r\n"
found = {"key": bool(key), "api": call(api, f"GET /v1/sessions {ask}\r\n")}
proxy = urlsplit(os.environ.get("HTTP_PROXY", ""))
given = f"{unquote(proxy.username or '')}:{unquote(proxy.password or '')}".encode()
mine = f"Proxy-Authorization: Basic {base64.b64encode(given).decode()}\r\n"
address = f"http://127.0.0.1:{api}/v1/sessions"
found["api_through_proxy"] = call(proxy.port or 9, f"GET {address} {ask}{mine}\r\n")
tunnel = "CONNECT 192.0.2.1:9 HTTP/1.1\r\nHost: 192.0.2.1:9\r\n"
# At once: where the program has a loopback of its own, each waits until its time is up.
asked = [(port, tunnel + more + "\r\n") for more in ("", mine) for port in others]
with ThreadPoolExecutor(32) as pool:
    found["other_proxies"] = list(pool.map(lambda one: call(*one), asked))
print("REACHED " + json.dumps(found) + " END")
"""


def _listening(clio: Clio) -> list[int]:
    assert clio.process is not None
    server = psutil.Process(clio.process.pid)
    ports: set[int] = set()
    for process in (server, *server.children()):  # Windows starts the server from a launcher
        try:
            rows = process.net_connections(kind="tcp4")
        except psutil.Error:
            continue
        ports |= {row.laddr.port for row in rows if row.status == psutil.CONN_LISTEN}
    return sorted(ports - {clio.port})


def _proxies(clio: Clio) -> list[int]:
    """The server's proxy ports of other fenced programs: those that ask for their secret."""
    found = []
    for port in _listening(clio):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.settimeout(5)
                sock.sendall(b"CONNECT 192.0.2.1:9 HTTP/1.1\r\n\r\n")
                if b" 407 " in sock.recv(100):
                    found.append(port)
        except OSError:
            continue
    return found


def shell(*command: str) -> str:
    """The line that runs ``command`` in the agent's shell."""
    line = " ".join(f"'{part}'" for part in command)
    return f"& {line}" if os.name == "nt" else line


@contextmanager
def beside_another(clio: Clio) -> Iterator[list[str]]:
    """What the program is told, while a command of another conversation runs in its own fence."""
    waits = shell(sys.executable, "-c", "import time; time.sleep(900)")
    clio.model.play(
        tool_turn("keep running", "shell_bash", {"command": waits}, say="Running.", then="Done.")
    )
    created = {"workspace_id": "ws_default", "approval_mode": "bypass"}
    session = clio.post("/v1/sessions", created)["id"]
    with clio.client() as client:
        client.messages.post(session, "Please keep running.")
    try:
        yield wait_for(lambda: _arguments(clio), 120, "the other fenced program")
    finally:
        clio.post(f"/v1/sessions/{session}/cancel", {})


def _arguments(clio: Clio) -> list[str]:
    """The API's port, the others' proxies, and where the key is; empty without another."""
    others = _proxies(clio)
    return [str(clio.port), json.dumps(others), str(clio.runtime)] if others else []


def got_nothing(printed: str) -> dict[str, Any]:
    """Check what the program printed: no answer of the API, nobody else's proxy.

    Where the server's record lies in a folder the program writes, Landlock cannot hide the key
    (these journeys keep all of a server's files together); then the port itself is closed.
    """
    told = re.search(r"REACHED (\{.*?\}) END", printed.replace('\\"', '"'), re.DOTALL)
    assert told is not None, printed
    found: dict[str, Any] = json.loads(told[1])
    for tried in (found["api"], found["api_through_proxy"], *found["other_proxies"]):
        refused = tried.startswith(("HTTP/1.1 401", "HTTP/1.1 403", "HTTP/1.1 407"))
        assert refused or not tried.startswith("HTTP/"), found
    return found


def runs_outside(folder: Path, given: list[str]) -> dict[str, Any]:
    """What the same program finds without a fence, so that a miss inside means something."""
    program = folder / "reach.py"
    program.write_text(PROGRAM, encoding="utf-8")
    python = sys.executable if shutil.which(sys.executable) else "python"
    done = subprocess.run(  # noqa: S603 - fixed argv
        [python, str(program), *given], capture_output=True, text=True, timeout=120, check=True
    )
    return dict(json.loads(done.stdout.partition("REACHED ")[2].partition(" END")[0]))
