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
    monkeypatch.setattr(windows_containers, "_GIVEN", {})
    found = {name: tmp_path / name for name in ("plugin", "data", "scratch", "work", "keys")}
    for folder in found.values():
        folder.mkdir()
        (folder / "file").write_text("x", encoding="utf-8")
    return found


def test_a_workers_container_opens_its_own_folders_and_nothing_else(
    places: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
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
        assert f"127.0.0.1:{config['proxy']}" in spawn.env_overlay["HTTPS_PROXY"]
        assert spawn.reads_enforced and sandbox.no_way_around_proxy(spawn.result)
        assert not sandbox.no_way_around_proxy(state)
    finally:
        spawn.release()


def test_a_folder_with_something_closed_inside_is_no_containers(places: dict[str, Path]) -> None:
    from clio_agent.runtime.read_rules import FenceReadSpec

    around = places["keys"].parent
    with pytest.raises(windows_containers.NotExpressible) as refused:
        windows_containers.plan(
            FenceReadSpec(False, roots=(str(around),), denied=(places["keys"],)), []
        )
    assert refused.value.reason is windows_containers.Containers.closed_inside


def test_the_helper_inside_names_its_own_port_and_windows_names() -> None:
    assert launch.capability_sid("registryRead") == REGISTRY_READ
    given = {"HTTPS_PROXY": "http://clio:s@127.0.0.1:81", "OTHER": "127.0.0.1:81"}
    assert launch.proxied(given, 81, 92) == {
        "HTTPS_PROXY": "http://clio:s@127.0.0.1:92",
        "OTHER": "127.0.0.1:81",
    }


def test_a_program_that_opens_the_null_device_is_told_what_its_message_means() -> None:
    git = "fatal: could not open '/dev/null' for reading and writing: Permission denied"
    assert "NUL" in windows_containers.null_device_note(git)
    assert windows_containers.null_device_note("Error: EPERM: operation, open '\\\\.\\nul': denied")
    assert not windows_containers.null_device_note("annul.txt: Permission denied")
