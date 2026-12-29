"""What a server downloads when it starts, and what a stopped browser download leaves.

The boundary is the installer CLIO starts: Playwright's command, given its temporary folder
in the environment. A stand-in takes its place through ``PLAYWRIGHT_NODEJS_PATH`` (the
variable Playwright's own driver reads), writes a download the way Playwright does and
runs until it is stopped. Nothing is downloaded.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import psutil
import pytest

from clio_agent.gact.browser import driver, install, staging
from clio_agent.launch_settings import (
    REASON_PREPARED_ON_FIRST_USE,
    STARTED_BY_SCRIPT_ENV,
    STOP_WITH_LAST_CLIENT_ENV,
)
from clio_agent.runtime import managed_packages_bg, own_downloads

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-in installer is a #! script")

STAND_IN = """#!{python}
import os, pathlib, tempfile, time
folder = pathlib.Path(tempfile.mkdtemp(prefix="playwright-download-"))
(folder / "chromium.zip").write_bytes(b"0" * 1024)
half = pathlib.Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"]) / "chromium-{revision}"
half.mkdir(exist_ok=True)
(half / "chrome").write_bytes(b"0")
pathlib.Path("{log}").open("a").write(f"{{os.getpid()}} {{folder}}\\n")
time.sleep(120)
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
    text = STAND_IN.format(python=sys.executable, revision=install.chromium_revision(), log=log)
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


def _until(predicate: Callable[[], object], what: str, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


def _left(root: Path) -> list[str]:
    return [p.name for pattern in (".staging-*", "chromium-*") for p in root.glob(pattern)]


@pytest.mark.parametrize("marker", [STOP_WITH_LAST_CLIENT_ENV, STARTED_BY_SCRIPT_ENV])
def test_a_server_a_script_started_downloads_nothing_until_a_first_use(
    marker: str, installer: Callable[[], list], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_BROWSER_PREPARE_AT_START", "1")
    monkeypatch.setenv(marker, "1")

    for outcome in (install.prepare_at_start(), managed_packages_bg.prepare_at_start()):
        answer = outcome.result(timeout=5)
        assert (answer["status"], answer["reason"]) == ("skipped", REASON_PREPARED_ON_FIRST_USE)
    assert installer() == []

    with pytest.raises(install.BrowserError) as preparing:
        install.chromium_for_action(1.5)
    assert preparing.value.reason == install.REASON_PREPARING
    assert "200 MB" in preparing.value.message
    _until(installer, "the first use to start the installer")


def test_the_first_document_tool_call_starts_the_packages_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.gact.document_tools import build_prepare_document_runtime_tool
    from clio_agent.tools.execution import tool_workspace_context

    monkeypatch.setenv(STOP_WITH_LAST_CLIENT_ENV, "1")
    monkeypatch.setattr(managed_packages_bg, "USE_WAIT_S", 1.0)
    worker, asked = tmp_path / "python", tmp_path / "asked"
    worker.write_text(f'#!/bin/sh\necho "$@" > "{asked}"\nexec sleep 120\n', encoding="utf-8")
    worker.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(worker))
    own_downloads.allow()
    try:
        with tool_workspace_context(tmp_path):
            answer = build_prepare_document_runtime_tool()()
    finally:
        own_downloads.end_all(grace_s=0)
        own_downloads.allow()

    assert (answer["status"], answer["reason"]) == ("preparing", "managed_packages_preparing")
    assert "minutes" in answer["message"]
    # Chromium is the browser plugin's: a document agent does not download it.
    assert "--without-browser" in asked.read_text(encoding="utf-8")


def test_a_stopped_download_leaves_nothing_behind(
    installer: Callable[[], list[tuple[int, Path]]],
    system_temp: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLIO_BROWSER_PREPARE_AT_START", "1")  # a person's server
    outcome = install.prepare_at_start()
    _until(installer, "the server's start to run the installer")
    ((_, download),) = installer()
    root = install.browsers_root()
    assert download.is_relative_to(root) and list(system_temp.iterdir()) == []

    own_downloads.end_all()  # what a stopping server does

    assert outcome.result(timeout=30)["reason"] == own_downloads.REASON_SERVER_STOPPING
    assert _left(root) == [] and list(system_temp.iterdir()) == []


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
