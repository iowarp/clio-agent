"""A plugin's code in its own process: what it can do, what it cannot, and how it ends.

A real plugin is installed and trusted in a real server, and its process runs in each fence
this computer has. ``docs/design/sdk/plugin-platform/briefs/README.md`` is for the others.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psutil
import pytest
from fastapi.testclient import TestClient

from clio import On
from clio._host_rules import HostAccess
from clio.commands import CommandNote
from clio.hooks.actions import Deny
from clio.hooks.events import ToolCallEvent
from clio_agent import paths
from clio_agent.gact import context
from clio_agent.gact.app import build_app
from clio_agent.gact.runtime import tool_permission_layers
from clio_agent.hooks import HookFailure, engine
from clio_agent.hooks._worker import MARK, PartFailed, WorkerProblem, WorkerUnavailable
from clio_agent.hooks._worker_messages import PartKind as Kind
from clio_agent.hooks._workers import end_leftovers, end_unwanted, run_in_worker, workers
from clio_agent.plugin_host import ServerHost, host_for
from clio_agent.plugins import installations
from clio_agent.plugins.declaration import PartKind
from clio_agent.plugins.npm_packages import NpmPackages
from clio_agent.plugins.npm_resolve import resolve
from clio_agent.plugins.running import run_part
from clio_agent.runtime import sandbox, sandbox_conformance
from clio_agent.server_port import claimed_port
from tests.fixtures.npm_registry import Registry

from ._host_worlds import HEADERS, ServerWorld

#: A real server, the plugin's environment and its processes, on a shared machine.
pytestmark = [pytest.mark.timeout(600), pytest.mark.linux_fence]

PLUGIN = Path(__file__).parents[1] / "fixtures" / "plugins" / "probe"


@functools.cache
def _fences() -> dict[str, sandbox.SandboxResult]:
    return {state.mechanism: state for state in sandbox_conformance.available_states()}


class World(ServerWorld):
    """A conversation that has the plugin."""

    def __init__(self, app: Any, client: TestClient, folder: Path) -> None:
        super().__init__(app, client, folder)
        made = client.post(
            "/v1/plugins/marketplaces", json={"source": str(PLUGIN)}, headers=HEADERS
        )
        assert made.is_success, made.text
        self.market = made.json()["marketplace"]
        self.add(self.main)

    def trust(self) -> None:
        said = self.client.post(f"/v1/plugins/marketplaces/{self.market}/trust", headers=HEADERS)
        assert said.is_success, said.text

    def add(self, conversation: str, change: str = "add") -> None:
        self.trust()
        done = self.client.patch(
            f"/v1/sessions/{conversation}/agent", json={change: ["probe"]}, headers=HEADERS
        )
        assert done.status_code == 200, done.text

    def of(self, conversation: str = "", access: HostAccess = HostAccess.full) -> ServerHost:
        return host_for("probe", None, conversation or self.main, app=self.app, access=access)

    async def tool(self, name: str, *, conversation: str = "", **arguments: Any) -> Any:
        access = HostAccess.read_only if name == "look" else HostAccess.full
        host = await asyncio.to_thread(self.of, conversation, access)
        return await run_in_worker(host, Kind.tool, name, arguments, module="plugin.py", attr=name)

    def says(self, answer: str) -> None:
        """Answer the next permission question as the app does."""

        self.when(
            lambda: self.client.get("/v1/permissions?status=pending", headers=HEADERS).json()[
                "permissions"
            ],
            lambda rows: self.client.post(
                f"/v1/permissions/{rows[0]['id']}", json={"action": answer}, headers=HEADERS
            ),
        )


@pytest.fixture(params=["codex", "landlock"])
def fence(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    state = _fences().get(str(request.param))
    if state is None:
        pytest.skip(f"this host has no {request.param} fence")
    monkeypatch.setattr(sandbox, "_STATE", state)
    monkeypatch.setattr(sandbox, "install_sandbox", lambda **_: state)
    return str(request.param)


@pytest.fixture
def world(
    fence: str, person_folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[World]:
    home = person_folder
    folder = home / "bench"
    folder.mkdir(parents=True)
    for name in ("HOME", "USERPROFILE"):  # Windows reads the second
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("CLIO_SECRET_STATION", "server-t0ken")
    monkeypatch.setenv("OPENAI_API_KEY", "model-k3y")
    # A server has one home; here each test has another.
    monkeypatch.setattr(installations, "_PROGRAMS", {})
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        yield World(app, client, folder)
    deadline = time.monotonic() + 30
    while workers():
        assert time.monotonic() < deadline, "a process outlived its server"
        time.sleep(0.1)
    left = [p for p in psutil.Process().children(recursive=True) if "worker_main" in str(_line(p))]
    assert not left


def _line(process: psutil.Process) -> list[str]:
    try:
        return process.cmdline()
    except psutil.Error:
        return []


async def test_a_process_reads_writes_and_sees_only_what_the_card_says(
    world: World, fence: str
) -> None:
    """Acceptance case 8: the vault, CLIO's files, another plugin's data, the person's keys, a
    file from a read-only tool, the server's credentials."""

    home = Path(os.environ["HOME"])
    data = paths.user_config_dir() / "plugins" / "data"
    own, other = data / "probe" / "kept.txt", data / "other" / "records"
    protected = [
        paths.vault_path() / "entry",
        paths.user_config_dir() / "config.yaml",
        paths.server_state_dir() / "sessions.json",
        other,
        home / ".ssh" / "id_ed25519",
    ]
    results = world.folder / "results.csv"
    for file in (*protected, own, results):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("private-c0ntent", encoding="utf-8")
    server = Path(f"/proc/{os.getpid()}/environ")
    outside = Path(sys.prefix) / f"worker-proof-{os.getpid()}.txt"  # not in a temp folder
    said = await world.tool(
        "try_out",
        read=[str(file) for file in (*protected, own, results, server)],
        write=[str(world.folder / "made.txt"), str(own), str(outside), str(protected[1])],
    )
    read, written = said["read"], said["write"]
    assert read[str(results)] == read[str(own)] == "private-c0ntent"
    for file in (*protected, server):
        assert read[str(file)].startswith("refused"), file
    assert written == {
        str(world.folder / "made.txt"): "written",
        str(own): "written",
        **{str(file): written[str(file)] for file in (outside, protected[1])},
    }
    made = outside.exists()
    outside.unlink(missing_ok=True)
    assert not made and written[str(outside)].startswith("refused")
    if fence == "codex":  # the test's home is in a temp folder, which Landlock cannot part
        assert protected[1].read_text(encoding="utf-8") == "private-c0ntent"
    shown = str(said["environment"])
    assert "t0ken" not in shown and "k3y" not in shown
    assert said["limit"] == 3  # a default of the function's own

    kept = world.folder / "kept.txt"
    # It keeps a cache and temporary files, which packages look for as they load.
    places = ["$XDG_CACHE_HOME/kept", "$TMPDIR/kept", "$TEMP/kept"]
    tried, *own = (await world.tool("look", write=[str(kept), *places])).values()
    assert tried.startswith("refused") and not kept.exists(), "a tool that only reads wrote a file"
    assert set(own) == {"written"}, own


async def test_python_code_does_not_wait_for_the_plugins_npm_packages(
    world: World, fence: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = Registry()
    monkeypatch.setenv("npm_config_registry", registry.url)
    registry.publish("plot", "3.1.0", {"index.js": "export const plot = 42;"}, type="module")
    registry.open.clear()
    host = host_for("probe", None, world.main, app=world.app)
    scope = host.scope
    assert scope.declaration is not None and scope.root is not None
    (scope.root / "npm-lock.json").write_text(resolve(["plot@3.1.0"]).text, encoding="utf-8")
    stated = scope.declaration.model_copy(update={"npm_requirements": ("plot@3.1.0",)})
    object.__setattr__(scope, "declaration", stated)
    said = await run_in_worker(
        host, Kind.tool, "try_out", {"read": [], "write": []}, module="plugin.py", attr="try_out"
    )
    assert said["limit"] == 3
    registry.open.set()
    NpmPackages().remove(f"{world.market}/probe")
    registry.close()


#: A service of another program: a port CLIO itself listens on is closed to every plugin.
_SERVICE = """
from http.server import BaseHTTPRequestHandler, HTTPServer
class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"a page")
server = HTTPServer(("127.0.0.1", 0), Page)
print(server.server_port, flush=True)
server.serve_forever()
"""
#: An address of the internet. Nothing is sent there: :func:`service` answers for it.
_SOMEWHERE = "93.184.215.14"


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """The port of a service on this computer that also answers at an address of the internet."""

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):  # this computer's own way out
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    find, connect = socket.getaddrinfo, socket.create_connection

    def here(host: Any) -> Any:
        return "127.0.0.1" if host == _SOMEWHERE else host

    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: find(here(host), *a, **k))
    monkeypatch.setattr(
        socket, "create_connection", lambda to, *a, **k: connect((here(to[0]), to[1]), *a, **k)
    )
    with subprocess.Popen(
        [sys.executable, "-c", _SERVICE], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as server:
        assert server.stdout is not None
        yield int(server.stdout.readline())
        server.kill()


@pytest.mark.skipif(
    sys.platform != "linux",
    reason="the address stands for this computer, whose own ports only the Linux fence closes",
)
@pytest.mark.parametrize("fence", ["codex"], indirect=True)
async def test_a_host_nobody_declared_is_closed_until_the_person_opens_it(
    world: World, service: int
) -> None:
    there = {"host": _SOMEWHERE, "port": service}
    world.says("deny")
    assert (await world.tool("tunnel", **there)).startswith("refused")
    assert (await world.tool("tunnel", **there)).startswith("refused")  # and not asked again
    # A yes in another conversation is kept with the plugin's trust.
    branch = world.branch(world.main)
    world.says("allow")
    assert await world.tool("tunnel", conversation=branch, **there) == "a page"
    assert await world.tool("tunnel", conversation=branch, **there) == "a page"

    # A service on this computer is asked about like any other, and then at its own address.
    url = f"http://localhost:{service}/"
    world.says("deny")
    assert (await world.tool("fetch", url=url)).startswith("refused")
    assert (await world.tool("fetch", url=url)).startswith("refused")
    world.says("allow")
    assert await world.tool("fetch", conversation=branch, url=url) == "a page"
    assert await world.tool("fetch", conversation=branch, url=url) == "a page"
    # CLIO's own service stays closed, and nobody is asked.
    own = f"http://127.0.0.1:{claimed_port()}/v1/health"
    assert (await world.tool("fetch", url=own)).startswith("refused")


async def test_a_question_goes_with_the_process_that_asked(world: World, service: int) -> None:
    call = asyncio.create_task(world.tool("tunnel", host=_SOMEWHERE, port=service))

    def pending() -> list[Any]:
        return world.client.get("/v1/permissions?status=pending", headers=HEADERS).json()[
            "permissions"
        ]

    deadline = time.monotonic() + 60
    while not pending():
        assert time.monotonic() < deadline and not call.done(), "nobody was asked"
        await asyncio.sleep(0.1)
    call.cancel()
    while pending():
        assert time.monotonic() < deadline, "the question outlived the process"
        await asyncio.sleep(0.1)


async def test_under_the_strict_policy_a_process_reads_its_folders_only(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_SANDBOX_STRICT_READS", "true")
    # Not in a temp folder, which every program may write and so read.
    science = Path(sys.prefix).parent / f".worker-proof-{os.getpid()}.csv"
    own = world.folder / "own.csv"
    try:
        for file in (science, own):
            file.write_text("1,2", encoding="utf-8")
        said = await world.tool("try_out", read=[str(science), str(own)], write=[])
    finally:
        science.unlink(missing_ok=True)
    assert said["read"][str(own)] == "1,2" and said["read"][str(science)].startswith("refused")


async def test_a_process_is_kept_for_its_conversation_and_ends_with_the_plugin(
    world: World,
) -> None:
    first = await world.tool("count")
    again, other = await asyncio.gather(world.tool("count"), world.tool("count", word="other"))
    assert first[:1] + sorted([again[0], other[0]]) == [1, 2, 3]
    assert first[1] == again[1] == other[1] and again[2] == 2 and first[3] == world.main
    branch = world.branch(world.main)
    apart = await world.tool("count", conversation=branch)
    assert apart[0] == 1, "one conversation saw what the plugin kept in another"

    with pytest.raises(PartFailed) as refused:
        await world.tool("borrow", module="client")
    assert "is not available to a plugin's code; use PluginHost" in str(refused.value)
    assert refused.value.where.startswith("plugin.py:")
    with pytest.raises(PartFailed, match="not available to a plugin's code"):
        await world.tool("borrow", module="clio_agent.vault")

    said = await run_part(world.of(), PartKind.command, "probe", {"args": "hello"})
    assert said == CommandNote("hello in bench")
    page = functools.partial(run_part, world.of(access=HostAccess.data), PartKind.data, "page")
    assert await page({"request": {"n": 1}}) == {"asked": {"n": 1}}
    assert await page({"request": {"bytes": True}}) == bytes(range(256))
    with pytest.raises(PartFailed) as changes:
        await page({"request": {"write": True}})
    assert changes.value.code == "read_only_host" or "read" in str(changes.value)

    running = workers()
    assert len(running) == 3  # one that reads and one that writes here, and the branch's
    world.add(world.main, "remove")
    end_unwanted()
    assert [worker.alive for worker in running].count(True) == 1, "not ended with the plugin"
    world.client.delete(f"/v1/sessions/{branch}", headers=HEADERS)
    assert not any(worker.alive for worker in running)


def test_a_command_runs_its_function_and_does_what_that_returned(world: World) -> None:
    listed = world.client.get(f"/v1/commands?session_id={world.main}", headers=HEADERS)
    row = next(row for row in listed.json()["commands"] if row["name"] == "/probe")
    shown = (row["title"], row["description"], row["argument_hint"], row["enabled"])
    assert shown == ("Say something", "Answers with a note.", "[words]", True)
    assert row["qualified_id"] == "/probe:probe"

    def run(typed: str) -> Any:
        path = f"/v1/sessions/{world.main}/commands/probe:probe"
        return world.client.post(path, json={"input": typed}, headers=HEADERS)

    def said() -> list[str]:
        path = f"/v1/sessions/{world.main}/messages"
        return [
            json.dumps(row) for row in world.client.get(path, headers=HEADERS).json()["messages"]
        ]

    before = len(said())
    assert run("draft").json()["result"] == {"type": "draft", "text": "Look at the bench."}
    assert run("nothing").json()["result"] == {"type": "done"}
    failed = run("fail")
    error = failed.json()["error"]
    assert (failed.status_code, error["error"]) == (502, "command_failed")
    assert "the bench is gone" in error["message"]
    assert error["details"]["at"].startswith("plugin.py:")
    assert len(said()) == before, "only a note is kept in the conversation"
    told = run("hello").json()["result"]
    assert told == {"type": "system_message", "text": "hello in bench"}
    assert len(said()) == before + 1 and "hello in bench" in said()[-1] + said()[0]


async def test_a_call_that_does_not_end_is_ended_with_its_process(world: World) -> None:
    first = await world.tool("count")
    call = asyncio.create_task(world.tool("slow", seconds=600))
    await asyncio.sleep(1)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    (worker,) = workers()
    ended = time.monotonic() + 30
    while worker.alive:
        assert time.monotonic() < ended, "the process went on after its call was stopped"
        await asyncio.sleep(0.1)
    assert (await world.tool("count"))[0] == 1  # a new process
    with pytest.raises(WorkerUnavailable) as gone:
        await world.tool("die")
    assert gone.value.problem is WorkerProblem.plugin_worker_died
    assert "die ran" in str(gone.value)
    mine = str(os.getpid())
    left = [p for p in psutil.process_iter() if _mark(p).startswith(f"{mine}:")]
    assert not left, "a program the plugin started outlived its process"
    assert (await world.tool("count"))[2] > first[2]


def _mark(process: psutil.Process) -> str:
    try:
        return process.environ().get(MARK, "")
    except (psutil.Error, OSError):
        return ""


@pytest.mark.parametrize("fence", ["codex"], indirect=True)
async def test_a_computer_that_lost_its_fence_asks_once_more(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person trusted a plugin CLIO could confine; now it cannot."""

    layers = (world.app, world.main, "look")
    assert not tool_permission_layers.unconfined(*layers)
    floor = sandbox.SandboxResult(sandbox.MECHANISM_NONE, False, sandbox.REASON_NOT_INSTALLED)
    monkeypatch.setattr(sandbox, "_STATE", floor)
    # A tool that says it only reads is asked about, now that nothing holds it to that.
    assert tool_permission_layers.tool_default(*layers) == "ask"
    monkeypatch.setenv("CLIO_SANDBOX_UNCONFINED_PLUGINS", "false")
    with pytest.raises(WorkerUnavailable, match="plugin_unconfined_forbidden") as refused:
        await world.tool("count")
    assert refused.value.problem is WorkerProblem.plugin_worker_refused and not workers()
    monkeypatch.delenv("CLIO_SANDBOX_UNCONFINED_PLUGINS")
    world.says("deny")
    with pytest.raises(WorkerUnavailable, match="plugin_unconfined_refused"):
        await world.tool("count")
    world.says("allow")
    assert (await world.tool("count"))[0] == 1
    # What they allowed is kept with their trust: nobody answers a second question here.
    assert (await world.tool("count", conversation=world.branch(world.main)))[0] == 1


def test_a_hook_that_fails_in_its_process_is_a_typed_failure(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance cases 9 to 11."""

    def fire(command: str, stop: threading.Event | None = None) -> Any:
        event = ToolCallEvent(
            session_id=world.main,
            tool_name="shell_bash",
            tool_input={"command": command},
            call=f"call:{world.main}/1",
        )
        token = context.set_app(world.app)
        try:
            return engine.Dispatcher().fire(On.tool_call, event, stop)
        finally:
            context.reset(token)

    refused = fire("rm")
    assert isinstance(refused.denied, Deny), refused.records
    assert refused.denied.reason == "no rm"
    assert fire("refuse").denied.reason == "not today"
    for word, failure in {
        "raise": HookFailure.hook_raised,
        "nonsense": HookFailure.hook_result_invalid,
        "die": HookFailure.hook_worker_died,
    }.items():
        outcome = fire(word)
        (record,) = outcome.records
        assert outcome.denied is None and record.failure is failure, record
    assert "ZeroDivisionError" in fire("raise").records[0].message
    assert "return 1 / 0" in fire("raise").records[0].message

    stop = threading.Event()
    threading.Timer(1, stop.set).start()
    began = time.monotonic()
    assert fire("hang", stop).stopped and time.monotonic() - began < 20
    assert fire("rm").denied is not None  # the next one has a process again


@pytest.mark.skipif(sys.platform == "win32", reason="a program of its own session")
def test_what_a_killed_server_left_is_ended() -> None:
    sleeper = [sys.executable, "-c", "import time; time.sleep(600)"]
    gone = subprocess.Popen(sleeper, env={**os.environ, MARK: "999999999:1.0"})
    began = psutil.Process().create_time()
    ours = subprocess.Popen(sleeper, env={**os.environ, MARK: f"{os.getpid()}:{began}"})
    try:
        end_leftovers()
        assert gone.wait(30) != 0 and ours.poll() is None
    finally:
        for process in (gone, ours):
            process.kill()
            process.wait()
