"""What a loaded agent's plugins download, who waits for it, and what a stopped one leaves.

The boundary is the installer CLIO starts: Playwright's command, given its temporary folder
in the environment. A stand-in takes its place through ``PLAYWRIGHT_NODEJS_PATH`` (the
variable Playwright's own driver reads), writes a download the way Playwright does and
runs until it is stopped. Nothing is downloaded.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from clio_agent.gact import agent_runtimes
from clio_agent.gact.browser import driver, install, staging
from clio_agent.gact.browser.settings import BrowserError
from clio_agent.runtime import managed_runtimes, own_downloads, preparation_workers

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-in installer is a #! script")

STAND_IN = """#!{python}
import os, pathlib, tempfile, time
folder = pathlib.Path(tempfile.mkdtemp(prefix="playwright-download-"))
(folder / "chromium.zip").write_bytes(b"0" * 1024)
half = pathlib.Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"]) / "chromium-{revision}"
half.mkdir(exist_ok=True)
(half / "chrome").write_bytes(b"0")
(half / "chrome").chmod(0o755)
pathlib.Path("{log}").open("a").write(f"{{os.getpid()}} {{folder}}\\n")
for _ in range(1200):
    if pathlib.Path("{finish}").exists():
        (half / "INSTALLATION_COMPLETE").touch()
        break
    time.sleep(0.1)
"""

#: A server's download, in a process of its own that a test can kill.
DOWNLOAD = "from clio_agent.gact.browser import install; install.ensure_chromium()"


@pytest.fixture
def system_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "system-temp"
    folder.mkdir()
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(folder))
    return folder


@pytest.fixture
def installer(
    tmp_path: Path, system_temp: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[], list[tuple[int, Path]]]]:
    """The stand-in installer; returns what it was started as: its pid and its download."""

    log = tmp_path / "installs.log"
    script = tmp_path / "node"
    text = STAND_IN.format(
        python=sys.executable,
        revision=install.chromium_revision(),
        log=log,
        finish=tmp_path / "finish",
    )
    script.write_text(text, encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv(driver.ENV, str(script))

    def started() -> list[tuple[int, Path]]:
        rows = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [(int(pid), Path(folder)) for pid, folder in (row.split(" ", 1) for row in rows)]

    own_downloads.allow()
    yield started
    own_downloads.end_all(grace_s=0)
    own_downloads.allow()
    for pid, _ in started():
        if psutil.pid_exists(pid):
            psutil.Process(pid).kill()
    for process in psutil.process_iter():
        with contextlib.suppress(psutil.Error, OSError):
            if preparation_workers.is_worker(process.cmdline()) and (
                process.environ().get(driver.ENV) == str(script)
            ):
                process.kill()


def _until(predicate: Callable[[], object], what: str, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


def _left(root: Path) -> list[str]:
    return [p.name for pattern in (".staging-*", "chromium-*") for p in root.glob(pattern)]


def test_a_tool_waits_for_a_download_that_runs_and_then_goes_on(
    installer: Callable[[], list[tuple[int, Path]]], tmp_path: Path
) -> None:
    from clio_agent.gact.browser.service import BrowserService
    from clio_agent.runtime.cancellation import cancellation_checker

    service = BrowserService()
    with cancellation_checker(lambda: bool(installer())), pytest.raises(BrowserError) as stopped:
        service.runtime_ready()  # the turn is stopped once the download runs
    assert stopped.value.reason == install.REASON_PREPARING
    assert len(installer()) == 1, "a stopped turn leaves the download running"

    waiting = threading.Thread(target=service.runtime_ready)
    waiting.start()
    waiting.join(2)
    assert waiting.is_alive()  # it blocks; it does not answer that the download runs
    (tmp_path / "finish").touch()
    waiting.join(30)
    assert not waiting.is_alive() and install.chromium_executable() is not None
    assert len(installer()) == 1  # it joined the download that ran


def test_the_loaded_plugins_decide_what_is_prepared(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []

    def runtime(name: str) -> managed_runtimes.Runtime:
        def prepare() -> managed_runtimes.Outcome:
            started.append(name)
            done: managed_runtimes.Outcome = concurrent.futures.Future()
            done.set_result({"status": "ready", "reason": "stand_in"})
            return done

        return managed_runtimes.Runtime(name, prepare, dict, lambda: "")

    stand_ins = {name: runtime(name) for name in managed_runtimes.RUNTIMES}
    monkeypatch.setattr(managed_runtimes, "RUNTIMES", stand_ins)
    app = SimpleNamespace(state=SimpleNamespace(server_boot=True))

    agent_runtimes.load(app, ["web", "literature"], why="test")
    time.sleep(0.2)
    assert started == []
    agent_runtimes.load(app, ["shell", "document-runtime", "pdf"], why="test")
    agent_runtimes.load(app, ["shell", "browser"], why="test")
    _until(lambda: len(started) == 3, "what the plugins need")
    assert sorted(started) == ["browser_runtime", "github_cli", "managed_packages"]


#: A server whose agent has the browser, for as long as it takes to start the download.
SERVER = """
import pathlib, sys, time
from clio_agent.runtime import managed_runtimes, preparation_workers
managed_runtimes.RUNTIMES[managed_runtimes.CHROMIUM].prepare()
while not pathlib.Path(sys.argv[1]).exists():
    time.sleep(0.05)
preparation_workers.server_stopping()
"""


def _run_server(log: Path) -> None:
    subprocess.run([sys.executable, "-c", SERVER, str(log)], check=True, timeout=60)  # noqa: S603


def test_a_download_outlives_the_server_that_started_it_and_the_next_one_joins_it(
    installer: Callable[[], list[tuple[int, Path]]], system_temp: Path, tmp_path: Path
) -> None:
    _run_server(tmp_path / "installs.log")
    ((pid, download),) = installer()
    assert psutil.pid_exists(pid) and download.is_relative_to(install.browsers_root())
    assert install.preparing_answer() is not None  # health and doctor see it, unowned

    assert managed_runtimes.wait(managed_runtimes.CHROMIUM, limit_s=2) is not None
    (tmp_path / "finish").touch()
    assert managed_runtimes.wait(managed_runtimes.CHROMIUM) is None
    assert len(installer()) == 1
    assert _left(install.browsers_root()) == [f"chromium-{install.chromium_revision()}"]
    assert list(system_temp.iterdir()) == []


def test_a_desktop_that_quits_ends_its_download_and_leaves_nothing(
    installer: Callable[[], list[tuple[int, Path]]],
    system_temp: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLIO_DESKTOP_MANAGED", "1")
    _run_server(tmp_path / "installs.log")
    ((pid, _),) = installer()
    _until(lambda: not psutil.pid_exists(pid), "the installer to end")
    _until(lambda: _left(install.browsers_root()) == [], "its partial files to go")
    assert list(system_temp.iterdir()) == []


def test_a_download_ends_when_its_home_is_removed(
    installer: Callable[[], list[tuple[int, Path]]], tmp_path: Path
) -> None:
    _run_server(tmp_path / "installs.log")
    ((pid, _),) = installer()
    shutil.rmtree(install.browsers_root().parents[1])
    _until(lambda: not psutil.pid_exists(pid), "the installer to end")
    time.sleep(1)
    assert not install.browsers_root().exists()


def test_the_next_server_removes_a_killed_servers_download_but_not_a_running_one(
    installer: Callable[[], list[tuple[int, Path]]], system_temp: Path
) -> None:
    server = subprocess.Popen([sys.executable, "-c", DOWNLOAD])  # noqa: S603 - fixed argv
    _until(installer, "the other server's installer")
    ((pid, download),) = installer()

    assert staging.remove_abandoned() == []  # another server of this home is downloading
    assert download.exists()

    server.kill()
    server.wait()
    assert staging.remove_abandoned() == []  # its installer outlived it and still writes
    assert download.exists()

    psutil.Process(pid).kill()
    _until(lambda: not psutil.pid_exists(pid), "the installer to end")
    assert len(staging.remove_abandoned()) == 2  # the staging and the half-unpacked browser
    assert _left(install.browsers_root()) == [] and list(system_temp.iterdir()) == []
