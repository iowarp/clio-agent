"""Only selected journeys, each group in a fresh interpreter with isolated state."""

import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

driver = """
import subprocess, sys, psutil, pytest
from sys import monitoring
forced = []
def on_kill(code, offset):
    frame = sys._getframe(1)
    while frame:
        if frame.f_code.co_filename.endswith('e2e/conftest.py'):
            forced.append((code.co_qualname, frame.f_code.co_name))
            break
        frame = frame.f_back
tool = monitoring.PROFILER_ID
monitoring.use_tool_id(tool, "record-teardown")
monitoring.register_callback(tool, monitoring.events.PY_START, on_kill)
for kill in (subprocess.Popen.kill, psutil.Process.kill):
    monitoring.set_local_events(tool, kill.__code__, monitoring.events.PY_START)
try:
    status = pytest.main()
finally:
    monitoring.free_tool_id(tool)
    print("Fixture forced stops:", forced)
sys.exit(status or int(bool(forced)))
"""

cases = {
    "rewind": [
        ("retained_sdk", "retained_sdk"),
        ("session_export_rewind", "retained_assignment_result_and_wait_follow_child_rewind"),
        ("ui_answered_add", "real_session_store_and_resident_ledgers_rollback_pagination"),
    ],
    "mixed": [("mixed_1971", "mixed_wait_1971")],
    "peers": [
        ("acp_peer", "notebook_peer"),
        ("acp_peer", "notebook_workspace_context"),
        ("external_agent", "weather_task"),
        ("external_agent", "weather_sdk"),
        ("peer_identity", "settled_identity"),
        ("script_own_tools", "a_stop_hook_restatement_keeps_the_runs_answer_once"),
    ],
    "coding": [("coder_package", "sdk_peer_session"), ("coder_package", "sdk_peer_flow")],
}


def run(key, selection, root):
    root.mkdir()
    env = dict(
        os.environ,
        CLIO_AGENT_HOME=str(root / "home"),
        CLIO_RUNTIME_STATE_DIR=str(root / "state"),
        CLIO_HOME_VAULT_DIR=str(root / "vault"),
        CLIO_E2E_PROOF_OUT=str(root),
        CLIO_VAULT_DIR="",
    )
    if key in ("rewind0", "rewind1"):
        env["CLIO_MCP_PAGE_PRESTART_S"] = "0"
    xml = root / "checks.xml"
    args = [f"e2e/test_{file}.py::test_{name}" for file, name in selection]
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
            f"--basetemp={root}/tmp",
            f"--junitxml={xml}",
            *args,
        ],
        env=env,
    )
    if key == "mixed":
        for file in sorted(Path("children-evidence").glob("case-*.json")):
            data = json.loads(file.read_text())
            print(file.name, [(row["check"], row["ok"]) for row in data.get("checks", [])])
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
        and all(
            name == "test_notebook_workspace_context" and "active fence" in reason
            for name, reason in skipped
        )
    )


lane = sys.argv[1]
with tempfile.TemporaryDirectory(dir="/tmp", prefix="cd4-") as tmp:
    groups = [[row] for row in cases[lane]] if lane == "rewind" else [cases[lane]]
    verdicts = [
        run(f"{lane}{i}" if lane == "rewind" else lane, group, Path(tmp).resolve() / str(i))
        for i, group in enumerate(groups)
    ]
    assert not list(Path(tmp).rglob("office-extract-*")), "unexpected background Office extraction"
assert not Path(tmp).exists(), tmp
print("Removed scratch tree:", tmp)
sys.exit(0 if all(verdicts) else 1)
