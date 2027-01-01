"""Which ways of separating plugin processes hold on Windows without MXC: facts, printed.

Temporary: it proves nothing about CLIO, it decides what CLIO builds
(``docs/design/sdk/plugin-platform/windows-fence.md``). A launcher without administrator rights
puts two plugins' processes in a container each and has them try everything; the agent's commands,
in Codex's fence, try the same beside them. The proof of the finished fence replaces this file.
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

from clio_agent.runtime import sandbox, sandbox_codex
from clio_agent.runtime.read_rules import ReadProfile
from clio_agent.runtime.sandbox_codex_probe import codex_home_dir

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(1200),
    pytest.mark.skipif(os.name != "nt", reason="it is about Windows' own separation"),
]


def _ways(*paths: str) -> list[str]:
    """The folders on the way to ``paths``, the drives first."""
    found = {str(parent): None for path in paths for parent in reversed(Path(path).parents)}
    return list(found)


def test_which_separation_holds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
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
    api, base = probe.Api(), tmp_path / "base"
    work, closed = base / "work", base / "closed"
    names = ("own-a", "own-b", "sign-in-a", "keys", "stores")
    for folder in (work, base / "notes", base / "many", *(closed / name for name in names)):
        folder.mkdir(parents=True)
        (folder / "file").write_text("x", encoding="utf-8")
    for number in range(5000):
        (base / "many" / f"{number}.txt").write_text("x", encoding="utf-8")
    runtime, way = probe.capability_sid("clio.runtime"), probe.capability_sid("clio.way")
    whole = "(OI)(CI)"
    folders = probe.tools()
    ways = _ways(str(closed), *folders)
    step("the person's own entry", lambda: probe.grant(str(base), api.user(), f"{whole}(F)"))
    step(
        "entries for programs",
        lambda: {path: probe.grant(path, runtime, f"{whole}(RX)") for path in folders},
    )
    step(
        "entries on the way",
        lambda: {path: probe.grant(path, way, "(RA,RC,S,X)") for path in ways},
    )
    plan = {
        "base": str(base),
        "paths": {
            "work": str(work / "file"),
            **{name: str(closed / name / "file") for name in names},
            "the person's settings": str(Path.home() / ".gitconfig"),
            "Windows' own": r"C:\Windows\System32\drivers\etc\hosts",
        },
        "runtime": runtime,
        "way capability": way,
        "way": ways,
        "result": str(base / "notes" / "host.json"),
        "host ready": str(base / "notes" / "host-ready.json"),
        "attack go": str(work / "attack-go.json"),
        "exempt": str(base / "notes" / "exempt.json"),
        "exempt done": str(base / "notes" / "exempt-done.json"),
    }
    Path(plan["paths"]["the person's settings"]).touch()
    probe.tell(base / "notes" / "plan.json", plan)

    def command(role: str, conf: dict[str, Any], tag: str) -> Any:
        """One of the agent's commands, in Codex's fence, closed off from the plugins' folders."""
        path = work / f"{tag}.json"
        probe.tell(path, conf)
        argv = ["-I", "-B", probe.__file__, role, str(path)]
        spawn = sandbox.wrap_confined(
            sys.executable,
            argv,
            write_roots=[work],
            profile=sandbox.PROFILE_SHELL,
            state=state,
            cwd=work,
            read_profile=ReadProfile(denied=(closed,), roots=()),
        )
        process = subprocess.Popen(
            [spawn.command, *spawn.args],
            cwd=work,
            env={
                **spawn.launch_env(os.environ),
                "CODEX_NETWORK_ALLOW_LOCAL_BINDING": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            **spawn.popen_kwargs,
        )
        return spawn, process

    def said(started: Any, timeout: float = 200) -> Any:
        spawn, process = started
        try:
            output, errors = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            output, errors = process.communicate()
        spawn.release()
        try:
            return json.loads(output)
        except ValueError:
            return {"exit": process.returncode, "output": output[-1500:], "errors": errors[-1500:]}

    argv = [sys.executable, "-I", "-B", probe.__file__, "host"]
    host = probe.start(
        api,
        [*argv, str(base / "notes" / "plan.json")],
        output=base / "notes" / "host.out",
        cwd=base,
        env=os.environ,
        ordinary_person=True,
    )
    ready = step("the host is ready", lambda: probe.wait_for(Path(plan["host ready"]), 700))
    pids = {"pytest, an administrator": os.getpid()}
    ports: dict[str, int] = {}
    if isinstance(ready, dict):
        pids, ports = {**pids, **ready["pids"]}, ready["ports"]
    conf = {
        "paths": plan["paths"],
        "way": [],
        "pids": pids,
        "ports": ports,
        "pipes": ready.get("pipes", {}) if isinstance(ready, dict) else {},
        "work": str(work),
    }
    step("a command", lambda: said(command("battery", conf, "command")))
    hunt = {"ready": str(work / "attack-ready.json"), "go": plan["attack go"], "seconds": 10}
    hunter = step("a hunting command", lambda: command("attack", hunt, "attack"))
    step("it is ready", lambda: probe.wait_for(Path(hunt["ready"]), 60))
    probe.tell(Path(plan["attack go"]), {})
    if isinstance(hunter, tuple):
        facts["a hunting command"] = said(hunter, 60)
    exempt = step(
        "the host asks for the exemption", lambda: probe.wait_for(Path(plan["exempt"]), 120)
    )
    if isinstance(exempt, dict):
        package = f"-p={exempt['sid']}"
        tool = ["CheckNetIsolation", "LoopbackExempt"]
        made = subprocess.run([*tool, "-a", package], capture_output=True, text=True, check=False)
        facts["the exemption"] = [made.returncode, made.stdout[-300:]]
        probe.tell(Path(plan["exempt done"]), {})
        step("the host", lambda: probe.finish(api, host, 300))
        subprocess.run([*tool, "-d", package], capture_output=True, check=False)
    else:
        step("the host", lambda: probe.finish(api, host, 300))
    step("the host found", lambda: probe.wait_for(Path(plan["result"]), 1))
    found = facts["the host found"]
    if isinstance(found, dict) and isinstance(facts["a hunting command"], dict):
        opened = facts["a hunting command"].get("opened", [])
        facts["plugins opened by a command as they started"] = sorted(
            set(opened) & set(found.get("started under attack", []))
        )

    # The account Codex gives a program that may not use the network has firewall rules. Codex
    # sets them up when its own record of the setup is gone; loopback stays open for CLIO's proxy.
    compose = sandbox_codex.synthesize_codex_profile

    def without_network(*args: Any, **kwargs: Any) -> dict[str, Any]:
        profile = compose(*args, **kwargs)
        profile["network"] = {**profile["network"], "enabled": False}
        return profile

    marker = codex_home_dir() / ".sandbox" / "setup_marker.json"
    facts["Codex's setup"] = json.loads(marker.read_text(encoding="utf-8"))
    marker.unlink()
    monkeypatch.setattr(sandbox_codex, "synthesize_codex_profile", without_network)
    offline = {**conf, "ports": {"pytest": probe._echo_server()}, "pids": {}, "pipes": {}}
    step("a command without the network", lambda: said(command("battery", offline, "offline"), 150))
    step("the same again", lambda: said(command("battery", offline, "offline-2"), 90))
    facts["Codex's setup afterwards"] = step(
        "the setup", lambda: json.loads(marker.read_text(encoding="utf-8"))
    )
    with capsys.disabled():
        print("\n=== WINDOWS SEPARATION FACTS ===\n" + json.dumps(facts, indent=1, default=str))
        print("=== END ===")
    assert isinstance(found, dict), facts.get("the host")
