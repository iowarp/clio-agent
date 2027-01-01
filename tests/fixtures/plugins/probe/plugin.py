"""A plugin that tries what a plugin's process must not be able to do, and says how it went."""

from __future__ import annotations

import base64
import http.client
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import clio
from clio import Capability, On, Plugin, Power, command, hook, tool, view_data
from clio.host import PluginHost

_CALLS = 0


def _read(path: str) -> str:
    try:
        return Path(path).read_bytes()[:4096].decode("utf-8", "replace")
    except OSError as exc:
        return f"refused: {type(exc).__name__}"


def _write(path: str) -> str:
    try:
        Path(path).write_text("written", encoding="utf-8")
    except OSError as exc:
        return f"refused: {type(exc).__name__}"
    return "written"


@tool
def try_out(read: list[str], write: list[str], limit: int = 3) -> dict[str, Any]:
    """Read and write files, and look around."""

    print("this goes to the diagnostics, not into the messages")
    return {
        "read": {path: _read(path) for path in read},
        "write": {path: _write(path) for path in write},
        "environment": dict(os.environ),
        "limit": limit,
        "path": sys.path,
    }


@tool(read_only=True)
def look(write: list[str]) -> dict[str, str]:
    """The same from a tool that says it only reads, and from a program it starts."""

    write = [os.path.expandvars(path) for path in write]
    found = {path: _write(path) for path in write}
    script = "import sys; open(sys.argv[1], 'w').write('from a program')"
    for path in write:
        subprocess.run([sys.executable, "-c", script, path], capture_output=True, check=False)
    return found


@tool
def fetch(url: str) -> str:
    """Open an address."""

    try:
        with urllib.request.urlopen(url, timeout=60) as answer:
            return str(answer.read().decode())
    except (urllib.error.URLError, OSError) as exc:
        return f"refused: {exc}"


@tool
def tunnel(host: str, port: int) -> str:
    """Open a connection through the proxy, as a client does for https."""

    proxy = urlsplit(os.environ["HTTPS_PROXY"])
    client = http.client.HTTPConnection(str(proxy.hostname), proxy.port or 80, timeout=60)
    signed = base64.b64encode(f"{proxy.username}:{proxy.password}".encode()).decode()
    client.set_tunnel(host, port, {"Proxy-Authorization": f"Basic {signed}"})
    try:
        client.request("GET", "/")
        return client.getresponse().read().decode()
    except OSError as exc:
        return f"refused: {exc}"


@tool
async def count(host: PluginHost, word: str = "call") -> list[Any]:
    """How often it was called in this process, and what the plugin's records say."""

    global _CALLS
    _CALLS += 1
    mine = _CALLS
    await host.records.append(word, {"n": mine})
    return [mine, os.getpid(), len(await host.records.query(word)), host.session.id]


@tool
def borrow(module: str) -> str:
    """Import something of CLIO that only the server has."""

    if module == "client":
        return str(clio.ClioClient)
    __import__(module)
    return "imported"


@tool(timeout=1)
async def slow(seconds: float) -> str:
    """Take a while."""

    time.sleep(seconds)
    return "done"


@tool
def die() -> None:
    """End the process it runs in, and leave a program behind."""

    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    # Windows has no SIGKILL; there SIGTERM ends the process at once.
    os.kill(os.getpid(), getattr(signal, "SIGKILL", signal.SIGTERM))


@hook(On.tool_call, title="Break", may=[Power.deny], tools="shell_bash")
def breaks(ev: Any) -> Any:
    what = ev.arguments["command"]
    if what == "die":
        os._exit(3)
    if what == "raise":
        return 1 / 0
    if what == "refuse":
        raise PermissionError("not today")
    if what == "hang":
        while True:
            pass
    if what == "nonsense":
        return 42
    return hook.deny(f"no {what}")


@command("probe", title="Say something", arguments="[words]")
async def say(args: str, host: PluginHost) -> Any:
    """Answers with a note."""

    if args == "nothing":
        return None
    if args == "draft":
        return command.draft("Look at the bench.")
    if args == "fail":
        raise ValueError("the bench is gone")
    return command.note(f"{args} in {Path(host.session.workspace).name}")


@view_data("page")
async def page(request: dict[str, Any], host: PluginHost) -> Any:
    if request.get("bytes"):
        return bytes(range(256))
    if request.get("write"):
        await host.records.append("page", {})
    return {"asked": request}


class Probe(Plugin):
    """Tries what it must not be able to do."""

    id = "probe"
    version = "1.0.0"
    tools = [try_out, look, fetch, tunnel, count, borrow, slow, die]
    hooks = [breaks]
    commands = [say]
    data = [page]
    capabilities = [Capability.session, Capability.records]
