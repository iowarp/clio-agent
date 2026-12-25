"""Installed Windows peer journeys, with post-fixture process and package receipts."""

import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import psutil
import pytest

from clio_agent.runtime import package_preparation

cases = {
    "filtered": ["test_filtered_launch.py::test_filtered"],
    "acp": [
        "test_acp_peer.py::test_notebook_peer",
        "test_acp_peer.py::test_notebook_workspace_context",
    ],
    "a2a": [
        "test_external_agent.py::test_weather_task",
        "test_external_agent.py::test_weather_sdk",
        "test_peer_identity.py::test_settled_identity",
    ],
}
forced = []
exits = []


def on_kill(code, offset):
    frame = sys._getframe(1)
    while frame:
        if frame.f_code.co_filename.replace("\\", "/").endswith("e2e/conftest.py"):
            forced.append((code.co_qualname, frame.f_code.co_name))
            break
        frame = frame.f_back


class Receipt:
    def pytest_collection_finish(self, session):
        cls = sys.modules["conftest"].Clio
        stop = cls.stop
        post = cls.post

        def record_error(server, *args, **kwargs):
            import httpx

            try:
                return post(server, *args, **kwargs)
            except httpx.HTTPStatusError as exc:
                print("POST FAILED", args[0], exc.response.status_code, exc.response.text[:800])
                raise

        cls.post = record_error

        def observe(server):
            if server.process is None:
                return stop(server)
            process = server.process
            cache = server.home / "cache" / "dr"
            before = package_preparation.current(cache) or {}
            deadline = time.monotonic() + 135
            while (
                before.get("state") in (None, "interrupted")
                and process.poll() is None
                and time.monotonic() < deadline
            ):
                time.sleep(0.25)
                before = package_preparation.current(cache) or {}
            children = []
            if process.poll() is None:
                children = psutil.Process(process.pid).children(recursive=True)
            stop(server)
            after = package_preparation.current(cache) or {}
            alive = [child.pid for child in children if child.is_running()]
            log = server.log_path().read_text(encoding="utf-8", errors="replace")
            receipt = {
                "pid": process.pid,
                "exit": process.returncode,
                "before": before.get("state"),
                "worker": before.get("pid"),
                "worker_seen": before.get("pid") in [child.pid for child in children],
                "after": after.get("state"),
                "children": len(children),
                "alive": alive,
                "tracebacks": log.count("Traceback (most recent call last)"),
            }
            print("SHUTDOWN", receipt)
            exits.append(receipt)

        cls.stop = observe


lane = sys.argv[1]
assert "CLIO_SKIP_BACKGROUND_PACKAGE_PREP" not in os.environ
assert "guard_no_guest" in sys.modules
with tempfile.TemporaryDirectory(prefix="peer-", dir=os.environ["RUNNER_TEMP"]) as tmp:
    root = Path(tmp).resolve()
    os.environ.update(
        CLIO_AGENT_HOME=str(root / "home"),
        CLIO_RUNTIME_STATE_DIR=str(root / "state"),
        CLIO_HOME_VAULT_DIR=str(root / "vault"),
        CLIO_VAULT_DIR="",
    )
    xml = root / "checks.xml"
    tool = sys.monitoring.PROFILER_ID
    sys.monitoring.use_tool_id(tool, "record-fixture-teardown")
    sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, on_kill)
    for kill in (subprocess.Popen.kill, psutil.Process.kill):
        sys.monitoring.set_local_events(tool, kill.__code__, sys.monitoring.events.PY_START)
    try:
        status = pytest.main(
            [
                "-vs",
                "-rs",
                "--tb=short",
                "-p",
                "no:cacheprovider",
                f"--basetemp={root / 't'}",
                f"--junitxml={xml}",
                *(f"e2e/{selector}" for selector in cases[lane]),
            ],
            plugins=[Receipt()],
        )
    finally:
        sys.monitoring.free_tool_id(tool)
        print("Fixture forced stops:", forced)
    for log in root.rglob("server-*.log"):
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            if "background download ended pid=" in line or "Proof guard:" in line:
                print(log.name, line[-240:])
    rows = ET.parse(xml).findall(".//testcase")
    skipped = [
        (row.get("name"), row.find("skipped").get("message"))
        for row in rows
        if row.find("skipped") is not None
    ]
    print("RECEIPT", lane, len(rows), "exit", status, "skipped", skipped)
    assert len(rows) == len(cases[lane]) and status == 0
    assert all(
        name == "test_notebook_workspace_context" and "active fence" in why for name, why in skipped
    )
    assert not forced and len(exits) >= len(rows)
    assert all(
        row["exit"] == 0
        and not row["alive"]
        and row["tracebacks"] == 0
        and row["worker_seen"]
        and row["before"] == "preparing"
        and row["after"] == "interrupted"
        for row in exits
    ), exits
assert not root.exists()
print("REMOVED", root)
