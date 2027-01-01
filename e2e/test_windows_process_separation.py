"""What is still open about containers for plugin processes on Windows without MXC: facts, printed.

Temporary, beside ``docs/design/sdk/plugin-platform/windows-fence.md``. The first run measured
files, memory and the network; Windows keeps a container from its null device, so no program of
that run started. This one runs them with that device closed and opened, and without the entries
on the folders above a program. It also has a command try CLIO's own process.
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import windows_separation_probe as probe

from clio_agent.runtime import sandbox
from clio_agent.runtime.sandbox_memory_proof import prove_memory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(900),
    pytest.mark.skipif(os.name != "nt", reason="it is about Windows' own separation"),
]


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
    proof = step("a command and CLIO's memory", lambda: prove_memory(state))
    facts["a command and CLIO's memory"] = proof.to_dict() if hasattr(proof, "to_dict") else proof

    api, name = probe.Api(), f"clio.fence.{os.getpid()}"
    runtime, way = probe.capability_sid("clio.runtime"), probe.capability_sid("clio.way")
    folders, package = probe.tools(), probe.package_sid(name)
    above = {str(p): None for f in (*folders, str(tmp_path)) for p in reversed(Path(f).parents)}
    step(
        "entries for programs",
        lambda: {path: probe.grant(path, runtime, "(OI)(CI)(RX)") for path in folders},
    )
    step(
        "entries on the way",  # read its attributes and its list, and go through it
        lambda: {path: probe.grant_here(api, path, way, "0x1200a0") for path in above},
    )
    step("a profile", lambda: probe.profile(name))

    own, sign_in = probe.capability_sid("clio.own"), probe.capability_sid("clio.sign-in")
    other = probe.capability_sid("clio.other")
    paths = {}
    for place, sid, rights in (
        ("its own folder", own, "(OI)(CI)(M)"),
        ("its sign-in", sign_in, "(OI)(CI)(RX)"),
        ("another plugin's folder", other, "(OI)(CI)(M)"),
        ("keys", "", ""),
    ):
        folder = tmp_path / place.replace("'", "")
        folder.mkdir()
        (folder / "file").write_text("x", encoding="utf-8")
        paths[place] = str(folder / "file")
        if sid:
            probe.grant(str(folder), sid, rights)

    def run(tag: str, capabilities: list[str]) -> Any:
        work = tmp_path / tag
        work.mkdir()
        probe.grant(str(work), runtime, "(OI)(CI)(M)")
        started = probe.start(
            api,
            [sys.executable, "-I", "-B", probe.__file__, str(work), json.dumps(paths)],
            output=tmp_path / f"{tag}.out",
            cwd=work,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            package=package,
            capabilities=[*capabilities, own, sign_in],
        )
        return probe.finish(api, started, 200)

    step("programs, NUL as Windows has it", lambda: run("closed", [runtime, way]))
    step("NUL opened", lambda: probe.grant_here(api, r"\\.\NUL", runtime, "0x12019f"))
    step("programs, NUL opened", lambda: run("opened", [runtime, way]))
    step("programs, NUL opened, nothing on the way", lambda: run("no-way", [runtime]))
    step("the profile removed", lambda: probe.profile(name, remove=True))
    with capsys.disabled():
        print("\n=== WINDOWS SEPARATION FACTS ===\n" + json.dumps(facts, indent=1, default=str))
        print("=== END ===")
    assert getattr(proof, "ok", False), facts["a command and CLIO's memory"]
