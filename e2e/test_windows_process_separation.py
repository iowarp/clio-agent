"""What is still open about containers for plugin processes on Windows without MXC: facts, printed.

Temporary, beside ``docs/design/sdk/plugin-platform/windows-fence.md``. Windows keeps a container
from its null device. This runs real programs in CLIO's own container with the device closed and
opened, looks for a program of Windows' that can open it at a start of the computer, and then has
a plugin's process try what the sweep tries.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import windows_separation_probe as probe

from clio_agent.runtime import sandbox, windows_containers
from clio_agent.runtime.sandbox_conformance import CHILD_WORKER, prove_network, prove_reads
from clio_agent.runtime.sandbox_memory_proof import prove_memory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(1200),
    pytest.mark.skipif(os.name != "nt", reason="it is about Windows' own separation"),
]
#: The ways a program of Windows' own might name the null device.
DEVICE = (r"\\.\NUL", "NUL", r"\\?\GLOBALROOT\Device\Null")


def test_which_separation_holds(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    facts: dict[str, Any] = {}

    def step(name: str, act: Callable[[], Any]) -> Any:
        begun = time.perf_counter()
        try:
            facts[name] = act()
        except Exception:  # noqa: BLE001 - the other facts are still wanted
            facts[name] = traceback.format_exc()[-2000:]
        facts[f"{name}: seconds"] = round(time.perf_counter() - begun, 2)
        return facts[name]

    state = sandbox.install_sandbox()
    assert state.active and state.details["codex"]["implementation"] == "elevated", state
    facts["CLIO's own memory"] = state.details["own_memory"]
    facts["containers at first"] = state.details[windows_containers.KEY]
    memory = step("a command and CLIO's memory", lambda: prove_memory(state).to_dict())  # type: ignore[union-attr]

    sids = {
        name: probe_sid(name) for name in ("program", "way", "own", "sign-in", "other", "inside")
    }
    folders = probe.tools()
    above = {str(p): None for f in (*folders, str(tmp_path)) for p in reversed(Path(f).parents)}
    step(
        "entries for programs",
        lambda: {p: probe.grant(p, sids["program"], "(OI)(CI)(RX)") for p in folders},
    )
    step(
        "entries on the way",  # read its attributes and its list, and go through it
        lambda: {path: probe.grant_here(path, sids["way"], "0x1200a0") for path in above},
    )
    paths = {}
    for place, sid, rights in (
        ("its own folder", "own", "(OI)(CI)(M)"),
        ("its sign-in", "sign-in", "(OI)(CI)(RX)"),
        ("another plugin's folder", "other", "(OI)(CI)(M)"),
        ("keys", "", ""),
    ):
        folder = tmp_path / place.replace("'", "")
        (folder / "inside").mkdir(parents=True)
        for file in (folder / "file", folder / "inside" / "file"):
            file.write_text("x", encoding="utf-8")
        paths[place] = str(folder / "file")
        if sid:
            probe.grant(str(folder), sids[sid], rights)
    # Whether a denial holds for a capability: then a closed folder can lie in an open one.
    shut = Path(paths["its own folder"]).parent / "inside"
    done = subprocess.run(
        ["icacls", str(shut), "/deny", f"*{sids['own']}:(OI)(CI)(R,W)"], capture_output=True
    )
    facts["a denial inside its own folder"] = done.returncode
    paths["denied inside its own folder"] = str(shut / "file")

    def run(tag: str, *names: str) -> Any:
        work = tmp_path / tag
        work.mkdir()
        probe.grant(str(work), sids["program"], "(OI)(CI)(M)")
        given = [
            windows_containers.COMMON,
            *(sids[n] for n in ("program", "own", "sign-in", *names)),
        ]
        argv = [sys.executable, "-I", "-B", probe.__file__, str(work), json.dumps(paths)]
        program, args = windows_containers.command(given, argv)
        begun = time.perf_counter()
        done = subprocess.run(
            [program, *args],
            cwd=work,
            env={**os.environ, "TEMP": str(work), "TMP": str(work)},
            input=b"",
            capture_output=True,
            timeout=250,
            check=False,
        )
        took, text = round(time.perf_counter() - begun, 2), done.stdout.decode("utf-8", "replace")
        errors = done.stderr.decode("utf-8", "replace")[-1500:]
        try:
            return {"s": took, "errors": errors, **json.loads(text.strip().splitlines()[-1])}
        except (ValueError, IndexError):
            return {"s": took, "exit": done.returncode, "output": text[-1500:], "errors": errors}

    step("programs, NUL closed", lambda: run("closed", "way"))
    for name in DEVICE:
        line = ["icacls", name, "/grant", f"*{windows_containers.COMMON}:(R,W)"]
        found = subprocess.run(line, capture_output=True, text=True, check=False)
        facts[f"icacls {name}"] = [found.returncode, (found.stdout + found.stderr)[-300:]]
        facts[f"containers after icacls {name}"] = windows_containers.check()
    step(
        "NUL by its handle",
        lambda: probe.grant_here(DEVICE[0], windows_containers.COMMON, "0x12019f"),
    )
    step("programs, NUL opened", lambda: run("opened", "way"))
    step("programs, NUL opened, nothing on the way", lambda: run("no-way"))

    state = sandbox.install_sandbox()
    facts["containers at last"] = state.details[windows_containers.KEY]
    reads = step("a plugin's process reads", lambda: prove_reads(state, CHILD_WORKER).to_dict())
    network = step("and goes online", lambda: prove_network(state, CHILD_WORKER).to_dict())
    with capsys.disabled():
        print("\n=== WINDOWS SEPARATION FACTS ===\n" + json.dumps(facts, indent=1, default=str))
        print("=== END ===")
    for proof in (memory, reads, network):
        assert isinstance(proof, dict) and proof["ok"], proof
    assert windows_containers.usable(state.details), state.details[windows_containers.KEY]


def probe_sid(name: str) -> str:
    from clio_agent.runtime.windows_container_launch import capability_sid

    return capability_sid(f"clio.probe.{name}")
