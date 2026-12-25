"""Only selected journeys, each group in a fresh interpreter with isolated state."""

import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

driver = """
import json, os, subprocess, sys, psutil, pytest
from pathlib import Path
from sys import monitoring
forced = []
ipc = []
class IpcReceipt:
    def pytest_runtest_setup(self, item):
        if item.name != 'test_mixed_wait_1971':
            return
        start = item.module.Clio.start
        def observe(server):
            start(server)
            record = json.loads((server.runtime / 'clio-runtime.version').read_text())
            folder = Path(record['memfd_dir'])
            owner = folder.parent / 'owner.txt'
            target = server.runtime / 'core-shm'
            assert folder.is_dir() and folder.drive == target.drive and folder.name == 'm'
            assert Path(owner.read_text().strip()) == target.resolve()
            assert folder.is_relative_to(Path(os.environ['TEMP']))
            print('IPC START', server.starts, folder, 'OWNER', target)
            ipc.append(folder)
        item.module.Clio.start = observe
def on_kill(code, offset):
    frame = sys._getframe(1)
    while frame:
        if frame.f_code.co_filename.replace(chr(92), '/').endswith('e2e/conftest.py'):
            forced.append((code.co_qualname, frame.f_code.co_name))
            break
        frame = frame.f_back
tool = monitoring.PROFILER_ID
monitoring.use_tool_id(tool, "record-teardown")
monitoring.register_callback(tool, monitoring.events.PY_START, on_kill)
for kill in (subprocess.Popen.kill, psutil.Process.kill):
    monitoring.set_local_events(tool, kill.__code__, monitoring.events.PY_START)
try:
    status = pytest.main(plugins=[IpcReceipt()])
finally:
    monitoring.free_tool_id(tool)
    print("Fixture forced stops:", forced)
if not status and os.environ['LANE'] == 'mixed':
    assert len(ipc) == 2 and ipc[0] == ipc[1]
    assert (ipc[0].parent / 'owner.txt').is_file()
    print("IPC owner retained after restart and shutdown", ipc[0])
sys.exit(status or int(bool(forced)))
"""

cases = {
    "rewind": [
        ("retained_sdk", "retained_sdk"),
        ("session_export_rewind", "retained_assignment_result_and_wait_follow_child_rewind"),
        ("ui_answered_add", "real_session_store_and_resident_ledgers_rollback_pagination"),
    ],
    "mixed": [("mixed_1971", "mixed_wait_1971")],
    "interrupt": [
        ("interrupt", "release[mail_received]"),
        ("interrupt", "release[stopped]"),
    ],
}


def run(key, selection, root):
    root.mkdir()
    scratch = root / "t"
    scratch.mkdir()
    env = dict(
        os.environ,
        LANE=key,
        TEMP=str(scratch),
        TMP=str(scratch),
        CLIO_AGENT_HOME=str(root / "home"),
        CLIO_RUNTIME_STATE_DIR=str(root / "state"),
        CLIO_HOME_VAULT_DIR=str(root / "vault"),
        CLIO_E2E_PROOF_OUT=str(root),
        CLIO_VAULT_DIR="",
    )
    if key in ("rewind0", "rewind1", "interrupt0", "interrupt1"):
        env["CLIO_MCP_PAGE_PRESTART_S"] = "0"
    xml = root / "checks.xml"
    args = [f"e2e/test_{file}.py::test_{name}" for file, name in selection]
    base = root / ("deep-runtime-stand-in-qualification" if key == "mixed" else "tmp")
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            driver,
            "-vs",
            "-rs",
            "--tb=short",
            "-p",
            "no:cacheprovider",
            f"--basetemp={base}",
            f"--junitxml={xml}",
            *args,
        ],
        env=env,
    )
    if key == "mixed":
        for file in sorted(Path("children-evidence").glob("case-*.json")):
            data = json.loads(file.read_text())
            print(file.name, [(row["check"], row["ok"]) for row in data.get("checks", [])])
            for field in ("wait_result", "rewait_result"):
                if field in data:
                    print(field, data[field])
    if not xml.exists():
        print("No JUnit output", key, result.returncode)
        return False
    checks = ET.parse(xml).findall(".//testcase")
    skipped = [
        (c.get("name"), c.find("skipped").get("message"))
        for c in checks
        if c.find("skipped") is not None
    ]
    print("RECEIPT", key, "cases", len(checks), "exit", result.returncode, "skipped", skipped)
    return (
        result.returncode == 0
        and sorted(c.get("name") for c in checks) == sorted("test_" + name for _, name in selection)
        and not skipped
    )


lane = sys.argv[1]
with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"], prefix="sdk-") as tmp:
    groups = [cases[lane]] if lane == "mixed" else [[row] for row in cases[lane]]
    verdicts = [
        run(lane if lane == "mixed" else f"{lane}{i}", group, Path(tmp).resolve() / str(i))
        for i, group in enumerate(groups)
    ]
    assert not list(Path(tmp).rglob("office-extract-*")), "unexpected background Office extraction"
assert not Path(tmp).exists(), tmp
print("Removed scratch tree:", tmp)
sys.exit(0 if all(verdicts) else 1)
