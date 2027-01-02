"""Harness for the end-to-end journeys: a real CLIO server with only the model scripted.

Each journey drives the person's job through the public HTTP/SSE API
(:mod:`clio_agent.client`) against a real ``clio-agent serve`` process: its agent loop,
MCP servers, permission gate, OS fence, clio-core daemon and stores on disk. The model is
``scripts/scripted_model_server.py``, served from this process, so a journey can change
its rules while CLIO runs and read what the model was asked.

The journeys live outside ``tests/`` on purpose: the unit-suite conftest starts a private
daemon, blocks the network and audits child processes, none of which fits a real server.
Every server here gets its own home, runtime state, clio-core ports and workspace,
and its whole process tree is ended at teardown.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import psutil
import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import scripted_model_server as scripted  # noqa: E402  # pyright: ignore[reportMissingImports]

from clio_agent.client import ClioClient, ClioOptions, Message  # noqa: E402

MODEL_ID = "clio-scripted"

# Most journeys' agents carry the browser, the document tools and a shell, as CLIO's own
# does, and loading such an agent downloads what its plugins need: hundreds of megabytes
# into the fresh home of each journey, for tools no journey calls. Both switches are off, so
# only a tool that needs a download would start it. ``test_plugin_downloads.py`` turns them
# on, with a stand-in installer.
os.environ.setdefault("CLIO_BROWSER_PREPARE_AT_START", "0")
# As ``clio_agent`` does at import: a journey may import the A2A SDK before it.
os.environ.setdefault("OTEL_INSTRUMENTATION_A2A_SDK_ENABLED", "false")
os.environ.setdefault("CLIO_SKIP_BACKGROUND_PACKAGE_PREP", "1")
NOTHING = {"text": "Nothing is scripted for that."}
READY_TIMEOUT_S = float(os.environ.get("CLIO_E2E_READY_TIMEOUT", "300"))
# The health row for the default marketplace (skills and tools set up in the background).
MARKETPLACE_ROW = "default_marketplace"
BUSY = {"running", "stopping"}


def assert_peer_idle_order(client: ClioClient, sid: str, handle: str) -> None:
    """Replay the wire order, even when a fast assignment write hides early idle from GET."""
    from clio_agent.client import MessageCompleted, SessionStatusChanged, TaskUpdated

    with client.sessions.events(sid) as events:
        completed = changed = 0
        for event in events:
            if isinstance(event, MessageCompleted):
                completed = event.id
            elif isinstance(event, TaskUpdated) and event.handle == handle:
                changed = event.id
            elif isinstance(event, SessionStatusChanged) and event.status == "idle":
                assert 0 < completed < changed < event.id, (completed, changed, event.id)
                return
    pytest.fail("Peer event stream ended before idle")


def tool_turn(
    user: str, tool: str, arguments: dict[str, Any], *, say: str, then: str
) -> list[dict[str, Any]]:
    """Rules for a turn that runs one built-in tool the way a model must.

    A model calls the tool when the request offers it. Built-in tools that are deferred
    (``tools.defer_builtins``) are only named in the prompt, so the model loads one with
    ``search_tools`` first. A rule naming a tool the request does not offer never matches,
    so the first rule calls an offered tool and the second loads a deferred one. ``+name``
    matches the tool whatever prefix its server gives it, and the call resolves by that
    suffix.
    """
    return [
        {
            "when": {"user": user, "step": 0},
            "reply": {"text": say, "calls": [{"name": tool, "arguments": arguments}]},
        },
        {
            "when": {"user": user, "step": 0},
            "reply": {
                "text": "Loading the tool.",
                "calls": [{"name": "search_tools", "arguments": {"query": f"+{tool} {tool}"}}],
            },
        },
        {
            "when": {"user": user, "after_tool": "search_tools"},
            "reply": {"text": say, "calls": [{"name": tool, "arguments": arguments}]},
        },
        {"when": {"after_tool": tool}, "reply": {"text": then}},
    ]


def wait_for(predicate: Callable[[], Any], timeout: float, what: str, step: float = 0.1) -> Any:
    """Poll ``predicate`` until it returns a truthy value; fail naming ``what``."""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > deadline:
            now = "".join(server.explain() for server in _RUNNING)  # ``what`` is from before
            pytest.fail(f"timed out after {timeout:.0f}s waiting for {what}\n=== now ==={now}")
        time.sleep(step)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _free_core_port_block(span: int = 5) -> int:
    """Five adjacent free ports below the ephemeral range for a private clio-core."""
    floor, ceiling = 20_000, 32_000
    for _ in range(400):
        base = floor + secrets.randbelow(ceiling - floor - span)
        with ExitStack() as probes:
            try:
                for offset in range(span):
                    probes.enter_context(socket.socket()).bind(("0.0.0.0", base + offset))  # noqa: S104
            except OSError:
                continue
            return base
    raise RuntimeError("no free five-port block for the private clio-core")


class Model:
    """The scripted model, served on a free loopback port from this process."""

    def __init__(self) -> None:
        self.script = scripted.Script({"rules": [], "default": NOTHING})
        self.server = scripted.Server(
            0,
            self.script,
            model=MODEL_ID,
            context_length=131072,
            delay_s=0.0,
            verbose=False,
        )
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def play(self, rules: list[dict[str, Any]], default: dict[str, Any] | None = None) -> None:
        """Replace the rules the model answers by (CLIO keeps running)."""
        with self.script.lock:
            self.script.data = {"rules": rules, "default": default or NOTHING}

    def requests(self) -> list[dict[str, Any]]:
        with self.script.lock:
            return list(self.script.journal)

    def journal(self, last: int = 12) -> str:
        """The latest requests, without their messages, for an assertion message."""
        rows = [{k: v for k, v in r.items() if k != "messages"} for r in self.requests()[-last:]]
        return json.dumps(rows, indent=1, default=str)[-6000:]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


#: The servers that run now.
_RUNNING: list[Clio] = []
#: The log of every server of this run, and how far it was read for what opening reads took.
_LOGS: dict[Path, int] = {}
#: What that was for each journey: ``[milliseconds, access entries, children]``.
_READS: dict[str, list[float]] = {}
#: How many journeys of this run failed: what a failed one left is kept to look at.
_FAILED = [0]


def failed_journeys() -> int:
    """How many journeys of this run failed so far."""
    return _FAILED[0]


_READS_LINE = re.compile(rb"sandbox reads (opened|closed) entries=(\d+) ms=([\d.]+)")
#: The client's port in a line of the access log: it differs for the same request.
_ACCESS_PORT_LINE = re.compile(r"^(INFO: +[\d.]+):\d+(?= - )")
#: What plugins' containers took of the whole run, by step: ``[milliseconds, how often]``.
_CONTAINERS: dict[bytes, list[float]] = {}
_CONTAINER_LINE = re.compile(
    rb"sandbox (container given|container tried|packages opened) .*?ms=([\d.]+)"
)
#: What a container refused, in the words of a server's log, and how often: also where it all
#: passed, since CLIO then runs the program outside one.
_REFUSED: dict[bytes, int] = {}
_REFUSED_LINE = re.compile(
    rb"sandbox container node [^\r\n]+(?:\r?\n\{[^\r\n]+)?|sandbox container left [^\r\n]+"
    rb"|plugin process not in a container [^\r\n]+|clio container: [^\r\n]+"
)


@pytest.fixture(autouse=True)
def _what_opening_reads_took(request: pytest.FixtureRequest) -> Iterator[None]:
    """On Windows, add up the time a journey's servers spent on access lists for their children."""
    yield
    row = _READS.setdefault(request.node.nodeid, [0.0, 0, 0])
    for path, read in list(_LOGS.items()):
        with contextlib.suppress(OSError), path.open("rb") as log:
            log.seek(read)
            new = log.read()
            _LOGS[path] = read + len(new)
            for kind, entries, ms in _READS_LINE.findall(new):
                row[0] += float(ms)
                row[1] += int(entries)
                row[2] += kind == b"opened"
            for line in _REFUSED_LINE.findall(new):
                _REFUSED[line] = _REFUSED.get(line, 0) + 1
            for step, ms in _CONTAINER_LINE.findall(new):
                took = _CONTAINERS.setdefault(step, [0.0, 0])
                took[0] += float(ms)
                took[1] += 1


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Count a failure, and in CI print it when it happens: a job cancelled at its limit prints no summary."""

    _FAILED[0] += report.failed
    if report.failed and os.environ.get("CI"):
        text = report.longreprtext[-8000:]
        sys.__stderr__.write(f"\n--- failed: {report.nodeid} ({report.when}) ---\n{text}\n")
        sys.__stderr__.flush()


def pytest_terminal_summary(terminalreporter: Any) -> None:
    """Say what the fence's read grants cost, most first (nothing where the fence needs none)."""
    rows = sorted((row, name) for name, row in _READS.items() if row[2])[::-1]
    if _CONTAINERS:
        terminalreporter.section("time spent on the containers of plugins' programs")
    for step, (ms, times) in _CONTAINERS.items():
        terminalreporter.write_line(
            f"{ms / 1000:7.1f} s  {times:5.0f} times  {ms / times:7.1f} ms each  {step.decode()}"
        )
    if _REFUSED:
        terminalreporter.section("what containers refused")
    for line, times in _REFUSED.items():
        terminalreporter.write_line(f"{times:5.0f} times  {line.decode(errors='replace')}")
    if not rows:
        return
    terminalreporter.section("time spent opening reads to fenced children")
    total = sum(row[0] for row, _ in rows) / 1000
    terminalreporter.write_line(f"{total:.1f} s in all")
    for (ms, entries, children), name in rows:
        terminalreporter.write_line(
            f"{ms / 1000:7.1f} s  {entries:4.0f} entries  {children:4.0f} children  {name}"
        )


class Clio:
    """One CLIO server on a private home; started, killed and restarted on the same store."""

    def __init__(
        self,
        root: Path,
        model: Model,
        *,
        workspace: Path,
        python: str = sys.executable,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.root = root
        self.model = model
        self.python = python
        self.extra_env = dict(extra_env or {})
        self.home = root / "home"
        self.runtime = root / "runtime"
        self.workspace = workspace
        #: The folder the server is started in, as a launcher or a service has one.
        self.started_in = workspace
        for folder in (self.home, self.runtime, self.workspace):
            folder.mkdir(parents=True, exist_ok=True)
        self.port = _free_port()
        self.token = secrets.token_urlsafe(24)
        self.core_port = _free_core_port_block()
        self.process: subprocess.Popen[bytes] | None = None
        self.starts = 0
        self._known: dict[int, float] = {}
        self._failed_before = failed_journeys()

    # -- process ---------------------------------------------------------- #

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def env(self) -> dict[str, str]:
        return {
            **os.environ,
            "CLIO_SECRET_STORE": os.environ.get("CLIO_SECRET_STORE", "memory"),
            "CLIO_AGENT_HOME": str(self.home),
            "CLIO_RUNTIME_STATE_DIR": str(self.runtime),
            "CLIO_CORE_PORT": str(self.core_port),
            # clio-core takes this much of the disk at once, whatever a journey stores.
            "CLIO_ARC_CTE_FILE_CAPACITY": "64MB",
            # The UI's default workspace is the journey's folder too.
            "CLIO_DEFAULT_WORKSPACE": str(self.workspace),
            "CLIO_LM_PROVIDER": "lm_studio",
            "CLIO_LM_API_BASE": self.model.base_url,
            "CLIO_LM_MODEL": MODEL_ID,
            # The owner contract of a managed serve: a bearer on every request, and the
            # graceful ``POST /v1/server/shutdown`` route.
            "CLIO_AUTH_TOKEN": self.token,
            "CLIO_SERVE_MANAGED": "1",
            "PYTHONUNBUFFERED": "1",
            **self.extra_env,
        }

    def log_path(self) -> Path:
        return self.root / f"server-{self.starts:02d}.log"

    def log_tail(self, chars: int = 6000) -> str:
        try:
            text = self.log_path().read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        rows = [row for row in text.splitlines() if "/v1/health" not in row]
        # A wait polls: its one request, over and over, would be all that the tail holds.
        asked = [_ACCESS_PORT_LINE.sub(r"\1", row) for row in rows]
        rows = [
            row
            for i, row in enumerate(rows)
            if asked[i] == row or asked[i] not in asked[max(0, i - 2) : i]
        ]
        tail = "\n".join(rows)[-chars:]
        # A startup failure logs its traceback early; the tail alone would hide its cause.
        first = next((i for i, row in enumerate(rows) if "Task runtime unavailable" in row), None)
        if first is None:
            return tail
        cause = "\n".join(rows[first : first + 80])
        return f"{cause}\n--- log tail ---\n{tail}"

    def start(self) -> None:
        """Start ``clio-agent serve`` and wait until its task runtime is ready."""
        assert self.process is None, "already running"
        self.starts += 1
        _LOGS.setdefault(self.log_path(), 0)
        with self.log_path().open("wb") as log:
            process = subprocess.Popen(  # noqa: S603 - fixed argv
                [
                    self.python,
                    "-m",
                    "clio_agent.ui.cli",
                    "serve",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(self.port),
                ],
                cwd=self.started_in,
                env=self.env(),
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                start_new_session=os.name != "nt",
            )
        self.process = process
        _RUNNING.append(self)
        self._remember(process.pid)
        deadline = time.monotonic() + READY_TIMEOUT_S
        boot: Any = None
        setup: Any = None
        last_error = ""
        while time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail(
                    f"CLIO exited with {process.returncode} before it was ready:\n"
                    + self.log_tail()
                )
            try:
                response = httpx.get(self.url + "/v1/health", headers=self._headers(), timeout=5.0)
                body = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                last_error = repr(exc)
                time.sleep(0.5)
                continue
            if not isinstance(body, dict):
                last_error = f"HTTP {response.status_code}: {str(body)[:300]}"
                time.sleep(0.5)
                continue
            if body.get("readiness") == "failed":
                failure = body.get("failure") or body.get("startup_failure")
                pytest.fail(
                    f"CLIO's startup failed: {json.dumps(failure, default=str)}\n" + self.log_tail()
                )
            boot = body.get("boot") or {}
            setup = next(
                (r for r in body.get("integrations") or [] if r.get("name") == MARKETPLACE_ROW),
                None,
            )
            # A person on a fresh home sees "setting up skills and tools" until the default
            # marketplace lands; the journeys' tools (shell, workspace) come from it.
            syncing = setup is not None and setup.get("reason") == "default_marketplace_syncing"
            if "task_runtime_ready" in (boot.get("marks") or {}) and not syncing:
                if setup is not None and setup.get("status") != "ready":
                    pytest.fail(
                        "CLIO's skills and tools could not be set up: "
                        f"{setup.get('summary')} (reason {setup.get('reason')})\n"
                        f"{setup.get('detail')}\n{self.log_tail()}"
                    )
                self._remember_tree()
                return
            time.sleep(0.5)
        pytest.fail(
            f"CLIO was not ready within {READY_TIMEOUT_S:.0f}s:\n{self._stacks(process)}"
            f"--- last health error ---\n{last_error}\n"
            f"--- last skills-and-tools row ---\n{json.dumps(setup, default=str)}\n"
            f"--- last health boot ---\n{json.dumps(boot, default=str)[-3000:]}\n"
            f"{self.log_tail()}"
        )

    def _stacks(self, process: subprocess.Popen[bytes]) -> str:
        """Every thread's stack of a server that is still starting (POSIX: SIGUSR1)."""
        usr1 = getattr(signal, "SIGUSR1", None)
        if usr1 is None or process.poll() is not None:
            return ""
        os.kill(process.pid, usr1)
        time.sleep(3)
        try:
            rows = self.log_path().read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        first = next((i for i, row in enumerate(rows) if "thread 0x" in row.lower()), None)
        if first is None:
            return ""
        return "--- thread stacks ---\n" + "\n".join(rows[first : first + 400]) + "\n"

    def stop(self) -> None:
        """Stop gracefully through the owner's shutdown route; end what is left over."""
        if self.process is None:
            return
        self._remember_tree()
        with contextlib.suppress(httpx.HTTPError):
            self.post("/v1/server/shutdown", timeout=10.0)
        try:
            self.process.wait(timeout=90)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process = None
        _RUNNING.remove(self)
        self._end_leftovers(grace_s=30.0)

    def kill(self) -> None:
        """End the server and its clio-core daemon at once, like a crash or a power cut."""
        assert self.process is not None
        self._remember_tree()
        self.process.kill()
        self.process.wait()
        self.process = None
        _RUNNING.remove(self)
        self._end_leftovers(grace_s=0.0)

    def close(self) -> None:
        if self.process is not None:
            self.stop()
        self._end_leftovers(grace_s=0.0)
        self._remove()

    def _remove(self) -> None:
        """Remove the home, the store and the logs, unless a journey failed since this was made.

        A server's home is 0.5 to 1.5 GB. On Windows :func:`folder_for` removes them.
        """
        shared = any(other.root == self.root for other in _RUNNING)
        if os.name == "nt" or shared or failed_journeys() != self._failed_before:
            return
        if not self.env()["CLIO_RUNTIME_STATE_DIR"]:  # then plugins keep their data elsewhere
            where = "from clio_agent.runtime.clear_secrets import plugin_folders_root as root; "
            found = subprocess.run(  # noqa: S603 - fixed argv
                [self.python, "-c", where + "print(root())"],
                env=self.env(),
                capture_output=True,
                text=True,
                check=True,
            )
            shutil.rmtree(found.stdout.strip(), ignore_errors=True)
        shutil.rmtree(self.root, ignore_errors=True)

    def core_pid(self) -> int | None:
        for pidfile in self.runtime.rglob("clio-runtime.pid"):
            with contextlib.suppress(OSError, ValueError, IndexError):
                return int(pidfile.read_text(encoding="utf-8").split()[0])
        return None

    def _remember(self, pid: int) -> None:
        with contextlib.suppress(psutil.Error):
            self._known[pid] = psutil.Process(pid).create_time()

    def _remember_tree(self) -> None:
        """Record the server's descendants and the clio-core daemon (by its pidfile)."""
        server = self.process.pid if self.process is not None else None
        for pid in (server, self.core_pid()):
            if not pid:
                continue
            self._remember(pid)
            with contextlib.suppress(psutil.Error):
                for child in psutil.Process(pid).children(recursive=True):
                    self._remember(child.pid)

    def _end_leftovers(self, grace_s: float) -> None:
        """End every process this server started that is still alive (identity-checked)."""
        alive: list[psutil.Process] = []
        for pid, created in list(self._known.items()):
            with contextlib.suppress(psutil.Error):
                process = psutil.Process(pid)
                if abs(process.create_time() - created) < 0.01 and process.is_running():
                    alive.append(process)
        if grace_s and alive:
            _, alive = psutil.wait_procs(alive, timeout=grace_s)
        for process in alive:
            with contextlib.suppress(psutil.Error):
                process.kill()
        psutil.wait_procs(alive, timeout=15)
        self._known = {}

    # -- API -------------------------------------------------------------- #

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def get(self, path: str, *, timeout: float = 30.0) -> Any:
        response = httpx.get(self.url + path, headers=self._headers(), timeout=timeout)
        response.raise_for_status()
        return response.json()

    def post(self, path: str, body: Any = None, *, timeout: float = 30.0) -> Any:
        response = httpx.post(self.url + path, json=body, headers=self._headers(), timeout=timeout)
        response.raise_for_status()
        return response.json() if response.content else None

    def client(self) -> ClioClient:
        return ClioClient(
            ClioOptions(
                url=self.url,
                token=self.token,
                launch=False,
                workspace=str(self.workspace),
                banner=False,
            ),
            timeout=60.0,
            stream_read_timeout=180.0,
        )

    def explain(self) -> str:
        """Context for a failed assertion: what the model was asked and the server log."""
        return (
            f"\n--- model journal ---\n{self.model.journal()}"
            f"\n--- server log (start {self.starts}) ---\n{self.log_tail()}"
            f"\n--- what the MCP servers printed ---\n{self.printed()}"
        )

    def allow_unconfined(self, session: str) -> bool:
        """Allow a plugin's tool CLIO asks about because nothing here confines it, if one waits."""
        rows = self.get(f"/v1/permissions?session_id={session}&status=pending")["permissions"]
        asked = [row for row in rows if row.get("reason") == "plugin_unconfined"]
        for row in asked:
            self.post(f"/v1/permissions/{row['id']}", {"action": "allow"})
        return bool(asked)

    def confines(self) -> bool:
        """Whether the fence here holds a plugin to its card. CLIO asks about its tools if not."""
        fence = self.get("/v1/system/sandbox")
        # On Windows its programs run in containers, which hold the network where the sandbox of
        # the agent's commands does not. The fence check proves that containers start there.
        contained = os.name == "nt" and fence["active"]
        return contained or bool(fence["network"]["enforced"])

    def printed(self) -> str:
        """The end of what each MCP server that started last wrote to its error output."""
        logs = (self.home / "state" / "logs" / "mcp").glob("*.log")
        latest = sorted(logs, key=lambda path: path.stat().st_mtime)[-4:]
        return "\n".join(
            f"{path.name}: {path.read_text(encoding='utf-8', errors='replace')[-1500:]}"
            for path in latest
        )


def walk_parts(messages: list[Message]) -> Iterator[Any]:
    """Every part of ``messages``, nested tool-result content included."""
    stack = [part for message in messages for part in message.parts]
    while stack:
        part = stack.pop()
        yield part
        stack.extend(part.content or [])


def tool_parts(messages: list[Message], suffix: str) -> list[Any]:
    """The parts that name a tool ending with ``suffix`` (``read_file`` -> ``fs_read_file``)."""
    return [part for part in walk_parts(messages) if (part.tool_name or "").endswith(suffix)]


def part_text(part: Any) -> str:
    """All text a part carries, its nested content included."""
    texts = [part.text or "", json.dumps(part.input) if part.input else ""]
    texts.extend(child.text or "" for child in (part.content or []))
    return "\n".join(text for text in texts if text)


@pytest.fixture(scope="session")
def model() -> Iterator[Model]:
    served = Model()
    yield served
    served.close()


@pytest.fixture(scope="session")
def folder_for() -> Iterator[Callable[[Path], Path]]:
    """The folder a journey uses for a path pytest gave it, with a person's own permissions.

    pytest makes its folders for their owner alone. On Windows that shuts out the account a
    fenced command runs under, which a person's folder does not: there the journey gets an
    ordinary folder. Never widen the access list of pytest's own.
    """
    with ExitStack() as cleanup:

        @cache
        def make(path: Path) -> Path:
            if os.name != "nt":
                return path
            folder = Path(tempfile.gettempdir()) / f"clio-e2e-{secrets.token_hex(12)}"
            folder.mkdir()
            if not os.environ.get("CI"):  # that computer is thrown away; removing takes minutes
                cleanup.callback(shutil.rmtree, folder, ignore_errors=True)
            return folder

        yield make


@pytest.fixture
def tmp_path(tmp_path: Path, folder_for: Callable[[Path], Path]) -> Path:
    """A journey's own folder: the files a person has there are read by what CLIO starts."""
    return folder_for(tmp_path)


@pytest.fixture(scope="session")
def workspace_for(folder_for: Callable[[Path], Path]) -> Callable[[Path], Path]:
    """The workspace of the server in a folder."""
    return lambda root: folder_for(root / "workspace")


@pytest.fixture(scope="session")
def clio(
    tmp_path_factory: pytest.TempPathFactory,
    model: Model,
    folder_for: Callable[[Path], Path],
    workspace_for: Callable[[Path], Path],
) -> Iterator[Clio]:
    """One server for the journeys that neither restart it nor change its release."""
    root = folder_for(tmp_path_factory.mktemp("clio"))
    # Chromium's own sandbox does not start for root, or where a container refuses namespaces.
    env = {"CLIO_BROWSER_ALLOW_UNSANDBOXED": "1"}
    # A conversation that rested for 30 minutes is read for memories. All the journeys take longer,
    # so one would find the request about an earlier one's conversation among its own.
    env["CLIO_MEMORY_IDLE_MINUTES"] = "1440"
    env["CLIO_ARC_CTE_FILE_CAPACITY"] = "256MB"  # every such journey stores in this one
    server = Clio(root, model, workspace=workspace_for(root), extra_env=env)
    try:
        server.start()
        yield server
    finally:
        server.close()


@pytest.fixture
def my_plugins(clio: Clio) -> Iterator[Path]:
    """The person's folder of plugin files on the shared server, empty again after a journey."""
    folder = Path(clio.get("/v1/plugins/mine", timeout=120)["folders"]["personal"])
    folder.mkdir(exist_ok=True)
    yield folder
    with httpx.Client(base_url=clio.url, headers=clio._headers(), timeout=120) as http:
        for row in http.get("/v1/plugins/mine").json()["plugins"]:
            http.delete("/v1/plugins/mine", params={"ref": row["ref"]}).raise_for_status()


@pytest.fixture
def outside() -> Iterator[Path]:
    """A folder no conversation may write in: not a temporary one, where commands may."""
    folder = Path.home() / f"clio-e2e-outside-{secrets.token_hex(4)}"
    folder.mkdir()
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def own_clio(
    tmp_path: Path, workspace_for: Callable[[Path], Path]
) -> Iterator[Callable[..., Clio]]:
    """Factory for a journey's own server and model (a restart or an older release)."""
    made: list[Clio] = []

    def make(
        name: str = "clio",
        *,
        python: str = sys.executable,
        extra_env: dict[str, str] | None = None,
    ) -> Clio:
        root = tmp_path / name
        server = Clio(
            root, Model(), workspace=workspace_for(root), python=python, extra_env=extra_env
        )
        made.append(server)
        return server

    yield make
    for server in made:
        try:
            server.close()
        finally:
            server.model.close()
