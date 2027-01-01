"""What CLIO asks of Windows to put a plugin's process in a container of its own."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from clio_agent.runtime import sandbox, windows_containers, windows_read_access
from clio_agent.runtime import windows_container_launch as launch
from clio_agent.runtime.read_profiles import plugin_worker_profile

#: Windows' own, from DeriveCapabilitySidsFromName("registryRead").
REGISTRY_READ = (
    "S-1-15-3-1024-1065365936-1281604716-3511738428-1654721687-432734479-3232135806-4053264122"
    "-3456934681"
)


@pytest.fixture
def places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "clio"))
    # Windows' side of it: this fence has accounts, and its entries are only written down.
    monkeypatch.setattr(windows_read_access, "used_by", lambda _details: True)
    for name in windows_containers._CERTIFICATES:
        monkeypatch.delenv(name, raising=False)
    for kept in ("_GIVEN", "_SHIELDED", "_HANDED"):
        monkeypatch.setattr(windows_containers, kept, {})
    found = {name: tmp_path / name for name in ("plugin", "data", "scratch", "work", "keys")}
    for folder in found.values():
        folder.mkdir()
        (folder / "file").write_text("x", encoding="utf-8")
    return found


def test_a_workers_container_opens_its_own_folders_and_nothing_else(
    places: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(windows_containers, "settings_for", lambda *_: {"NODE_OPTIONS": "x"})
    asked: list[list[str]] = []
    monkeypatch.setattr(
        "clio_agent.runtime.sandbox_cli._run_icacls", lambda argv: (asked.append(argv), (0, ""))[1]
    )
    found = {"state": "containers_usable", "null_device": "closed", "detail": ""}
    fence = {"codex": {"implementation": "elevated"}, "net_enforcement": "env-cooperative"}
    state = sandbox.SandboxResult("codex", True, "test", {**fence, "containers": found})
    profile = plugin_worker_profile(
        places["plugin"], None, places["data"], folders=(places["work"],)
    )
    spawn = sandbox.wrap_confined(
        "python",
        ["worker.py"],
        write_roots=[places["scratch"], places["data"]],
        profile=sandbox.PROFILE_SHELL,
        state=state,
        read_profile=profile,
    )
    try:
        script, config = spawn.args[3], json.loads(spawn.args[4])
        assert Path(script) == Path(launch.__file__)
        assert spawn.args[5] == "--" and spawn.args[-2:] == ["python", "worker.py"]
        # Every capability is one entry CLIO made.
        given = {argv[1]: argv[3] for argv in asked if "/grant" in argv}
        keys = {entry[1:].partition(":")[0] for entry in given.values()}
        assert set(config["capabilities"]) == keys
        rights = {Path(path): entry.rpartition(":")[2] for path, entry in given.items()}
        assert rights[places["work"]] == rights[places["plugin"]] == "(OI)(CI)(RX)"
        assert rights[places["scratch"]] == rights[places["data"]] == "(OI)(CI)(M)"
        assert places["keys"] not in rights and places["keys"].parent not in rights
        # Its way out is its own channel, and the record says that there is no other.
        (port,) = config["ports"]
        assert f"127.0.0.1:{port}" in spawn.env_overlay["HTTPS_PROXY"]
        assert spawn.env_overlay["NODE_OPTIONS"] == "x"
        assert spawn.reads_enforced and sandbox.no_way_around_proxy(spawn.result)
        assert not sandbox.no_way_around_proxy(state)
    finally:
        spawn.release()


def test_a_plugins_server_alone_gets_its_sign_in_and_its_data(
    places: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its data has a sign-in that it keeps itself, which is closed to everything else."""
    from clio_agent.runtime import clear_secrets
    from clio_agent.runtime.read_profiles import plugin_server_profile

    monkeypatch.setattr(windows_containers, "settings_for", lambda *_: {})
    asked: list[list[str]] = []
    monkeypatch.setattr(
        "clio_agent.runtime.sandbox_cli._run_icacls", lambda argv: (asked.append(argv), (0, ""))[1]
    )
    # The suite allows the whole temporary folder; a person's workspace is one folder.
    monkeypatch.setattr(
        "clio_agent.tools.file_policy.workspace_allowed_roots", lambda root: (Path(root),)
    )
    sign_in = clear_secrets.plugin_folder("notes")
    data = clear_secrets.plugin_data_root() / "notes"
    for folder in (sign_in, data / "config", data.parent / "other"):
        folder.mkdir(parents=True)
        (folder / "credentials.json").write_text("{}", encoding="utf-8")
    state = sandbox.SandboxResult(
        *("codex", True, "test"),
        details={"codex": {}, "containers": {"state": "containers_usable"}},
    )
    spawn = sandbox.wrap_confined(
        "python",
        ["server.py"],
        write_roots=[places["scratch"]],
        profile=sandbox.PROFILE_FLEET,
        state=state,
        handed=[sign_in, data],
        of_plugin=True,
        container=plugin_server_profile(
            places["plugin"], "python", [], workspace=str(places["work"]), own=[data]
        ),
        ports=(4711,),
    )
    try:
        rights = {Path(a[1]): a[3].rpartition(":")[2] for a in asked if "/grant" in a}
        assert rights[sign_in.resolve()] == "(OI)(CI)(RX)"
        assert rights[(sign_in / "credentials.json").resolve()] == "(RX)"
        assert rights[data.resolve()] == rights[places["work"]] == "(OI)(CI)(M)"
        assert rights[(data / "config" / "credentials.json").resolve()] == "(M)"
        for other in (data.parent, data.parent / "other", places["scratch"], places["keys"]):
            assert other.resolve() not in rights
        assert json.loads(spawn.args[4])["ports"][1:] == [4711]
    finally:
        spawn.release()


def test_what_is_closed_inside_a_folder_takes_no_entry_from_it(places: dict[str, Path]) -> None:
    """The keys are closed, and one file in them is given: its entry is its own."""
    from clio_agent.runtime.read_rules import FenceReadSpec

    around, keys = places["work"], places["work"] / "keys"
    keys.mkdir()
    (keys / "file").write_text("x", encoding="utf-8")
    spec = FenceReadSpec(False, roots=(str(keys / "file"),), denied=(keys,))
    wanted = windows_containers.plan(spec, [around])
    assert (wanted.reads, wanted.writes, wanted.shielded) == ((keys / "file",), (around,), (keys,))

    outer, asked = windows_containers.capability(around, write=True), []

    def icacls(argv: list[str]) -> tuple[int, str]:
        asked.append(argv[1:])
        return 0, outer if len(argv) == 2 and argv[1] == str(keys) else ""

    windows_containers.give(wanted, run=icacls)
    first, second, third = asked[:3]
    assert first[:2] == [str(keys), "/inheritance:d"] and second == [str(keys)]
    assert third[:3] == [str(keys), "/remove:g", f"*{outer}"]
    # Only then does the folder around it get its entry.
    assert [argv[0] for argv in asked if "/grant" in argv] == [str(keys / "file"), str(around)]


def test_a_program_clio_cannot_try_stays_in_the_other_fence(places: dict[str, Path]) -> None:
    with pytest.raises(windows_containers.NotExpressible) as refused:
        windows_containers.settings_for(("git", "status"), ())
    assert refused.value.reason is windows_containers.Containers.program_untried


def test_a_command_line_runs_in_a_container_when_all_its_programs_do(
    places: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of a shell that is what its line names. One that fails on the null device is not put in
    a container again: only running it shows what a script starts."""
    work = places["work"]
    for name in ("cmd", "node", "git"):
        (work / name).write_text("#!/bin/sh\n", encoding="utf-8")
        (work / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(work))
    monkeypatch.setattr(windows_containers, "_TRIED", {})
    monkeypatch.setattr(windows_containers, "_NEEDS_NULL", set())
    tried = []

    def fails(argv: list[str], *_rest: object, **_more: object) -> str:
        tried.append(Path(argv[0]).name)
        return ""

    monkeypatch.setattr(windows_containers, "_fails", fails)
    line = ("cmd", "/c", "echo start && node index.js")
    assert windows_containers.settings_for(line, ()) == {} and set(tried) == {"cmd", "node"}
    with pytest.raises(windows_containers.NotExpressible):
        windows_containers.settings_for(("cmd", "/c", "node index.js && git push"), ())
    assert not windows_containers.needs_null_device(line, "it broke")
    assert windows_containers.needs_null_device(line, "/dev/null: Permission denied")
    with pytest.raises(windows_containers.NotExpressible) as refused:
        windows_containers.settings_for(line, ())
    assert refused.value.reason is windows_containers.Containers.program_fails


def test_a_sign_in_clio_renews_stays_its_servers(places: dict[str, Path]) -> None:
    from clio_agent.runtime.read_rules import FenceReadSpec

    folder, asked = places["keys"], []

    def icacls(argv: list[str]) -> tuple[int, str]:
        asked.append(argv)
        return 0, ""

    wanted = windows_containers.plan(FenceReadSpec(False, roots=(str(folder),)), [])
    windows_containers.give(wanted, [folder], run=icacls)
    asked.clear()
    windows_containers.restored(folder / "file", run=icacls)
    entry = f"*{windows_containers.capability(folder, write=False)}:(RX)"
    assert asked == [["icacls", str(folder / "file"), "/grant", entry, "/Q"]]
    windows_containers.restored(places["work"] / "file", run=icacls)
    assert len(asked) == 1


def test_the_helper_inside_names_its_own_port_and_windows_names() -> None:
    assert launch.capability_sid("registryRead") == REGISTRY_READ
    given = {
        "HTTPS_PROXY": "http://clio:s@127.0.0.1:81",
        "OTHER": "127.0.0.1:81",
        "CLIO_FENCE_LOOPBACK": "81:token",
    }
    assert launch.moved(given, 81, 92) == {
        "HTTPS_PROXY": "http://clio:s@127.0.0.1:92",
        "OTHER": "127.0.0.1:81",
        "CLIO_FENCE_LOOPBACK": "92:token",
    }


def test_a_program_that_opens_the_null_device_is_told_what_its_message_means() -> None:
    git = "fatal: could not open '/dev/null' for reading and writing: Permission denied"
    assert "NUL" in windows_containers.null_device_note(git)
    assert windows_containers.null_device_note("Error: EPERM: operation, open '\\\\.\\nul': denied")
    assert not windows_containers.null_device_note("annul.txt: Permission denied")
