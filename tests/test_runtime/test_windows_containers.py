"""What CLIO asks of Windows to put a plugin's process in a container of its own."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from clio_agent import paths
from clio_agent.runtime import (
    clear_secrets,
    read_profiles,
    read_rules,
    sandbox,
    windows_container_findings,
    windows_containers,
    windows_entries,
    windows_linked_files,
    windows_read_access,
)
from clio_agent.runtime import windows_container_launch as launch
from clio_agent.runtime.read_profiles import (
    plugin_hook_profile,
    plugin_server_profile,
    plugin_worker_profile,
)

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
    monkeypatch.setattr(windows_container_findings, "_KNOWN", {})
    tried = []

    def fails(argv: list[str], *_rest: object, **_more: object) -> str:
        tried.append(Path(argv[0]).name)
        return ""

    monkeypatch.setattr(windows_containers, "_fails", fails)
    monkeypatch.setattr(windows_containers, "_entry", lambda *_: None)
    line = ("cmd", "/c", "echo start && node index.js")
    assert windows_containers.settings_for(line, ()) == {} and set(tried) == {"cmd", "node"}
    with pytest.raises(windows_containers.NotExpressible):
        windows_containers.settings_for(("cmd", "/c", "node index.js && git push"), ())
    assert not windows_containers.left(line, "it broke")
    assert windows_containers.left(line, "/dev/null: Permission denied")
    with pytest.raises(windows_containers.NotExpressible) as refused:
        windows_containers.settings_for(line, ())
    assert refused.value.reason is windows_containers.Containers.program_fails


def test_only_a_node_without_pipes_runs_what_may_need_them_outside(
    places: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also where a package it was installed with is what starts the program. No code is read for
    a Node that has them, whatever another one on the computer lacks."""
    lacks = {"NODE_OPTIONS": windows_containers.NODE_NO_CHILDREN}
    has = {"NODE_OPTIONS": windows_containers.NODE_CHILD_PIPES}
    nodes = [places["work"] / name / "node" for name in ("old", "new")]
    tried = {}
    for node, settings in zip(nodes, (lacks, has), strict=True):
        node.parent.mkdir()
        node.write_text("#!/bin/sh\n", encoding="utf-8")
        node.chmod(0o755)
        stat = node.stat()
        tried[os.path.normcase(node), stat.st_size, stat.st_mtime_ns] = settings
    monkeypatch.setattr(windows_containers, "_TRIED", tried)
    modules = places["plugin"] / "node_modules"
    for name, code in (("runs", "require('helps')"), ("helps", "")):
        (modules / name).mkdir(parents=True)
        (modules / name / "main.js").write_text(code, encoding="utf-8")
    old, new = ((str(node), str(modules / "runs" / "main.js")) for node in nodes)
    assert windows_containers.fits(old) and windows_containers.settings_for(old, ()) == lacks
    starts = 'require("node:child_process")'
    (modules / "helps" / "main.js").write_text(starts, encoding="utf-8")
    assert not windows_containers.fits(old)
    with pytest.raises(windows_containers.NotExpressible):
        windows_containers.settings_for(old, ())

    def read(*_: object) -> bool:
        raise AssertionError("its code was read")

    monkeypatch.setattr(windows_container_findings, "mentions", read)
    assert windows_containers.fits(new) and windows_containers.settings_for(new, ()) == has


def test_a_program_that_left_its_container_stays_out_until_its_package_changes(
    places: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also after CLIO starts again and the sandbox is set up again."""
    monkeypatch.setattr(windows_container_findings, "_KNOWN", {})
    package = places["plugin"]
    (package / "package.json").write_text("{}", encoding="utf-8")
    script, helper = package / "index.js", package / "helper.js"
    for file in (script, helper):
        file.write_text("1", encoding="utf-8")
    line = (sys.executable, str(script), "--token", "sesame")
    declared = ("npx", "-y", "runs@latest")
    assert windows_containers.left(line, "ERR_CLIO_CONTAINER_PIPES: spawn", declared)

    monkeypatch.setattr(windows_container_findings, "_KNOWN", {})  # CLIO started again
    windows_entries.write_receipt({"codex_version": "2"})
    assert "sesame" not in windows_entries.receipt_path().read_text(encoding="utf-8")
    other = (sys.executable, str(script), "--token", "another")
    for known in (line, other, declared):
        assert windows_containers.known_outside(known) and not windows_containers.fits(known)
    windows_containers.stays(declared)  # it starts another version now
    assert not windows_containers.known_outside(declared)

    helper.write_text("23", encoding="utf-8")
    assert not windows_containers.known_outside(line)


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
    assert "NUL" in windows_containers.unfit_note(git)
    assert windows_containers.unfit_note("Error: EPERM: operation, open '\\\\.\\nul': denied")
    assert not windows_containers.unfit_note("annul.txt: Permission denied")


def test_what_is_opened_outside_clio_is_listed_for_the_uninstallers(
    places: dict[str, Path],
) -> None:
    """``install/uninstall.ps1`` and the desktop's ``folder_access.rs`` read this list."""
    closed = places["work"] / "closed"
    closed.mkdir()
    own = paths.user_data_dir() / "x"
    own.mkdir(parents=True)
    capability = f"*{windows_containers.capability(places['work'], write=True)}"
    wanted = windows_containers.Plan(
        reads=(), writes=(places["work"], own), shielded=(closed,), settings={}
    )
    windows_containers.give(wanted, run=lambda _argv: (0, ""))
    windows_entries.write_receipt({"codex_version": "1"})  # setup runs again
    receipt = json.loads(windows_entries.receipt_path().read_text(encoding="utf-8"))
    assert receipt["codex_version"] == "1"
    assert sorted(receipt["entries"], key=lambda row: row["path"]) == [
        {"path": str(places["work"]), "trustees": [capability], "shielded": False, "below": False},
        {"path": str(closed), "trustees": [], "shielded": True, "below": False},
    ]


def test_a_command_uses_clios_proxy_where_codex_says_there_is_no_network(
    tmp_path: Path,
) -> None:
    """What Codex sets for the account with the firewall rules."""
    codex = {
        "SBX_NONET_ACTIVE": "1",
        "PIP_NO_INDEX": "1",
        "GIT_SSH_COMMAND": "cmd /c exit 1",
        "HTTPS_PROXY": "http://clio:secret@127.0.0.1:5",
        "PATH": os.pathsep.join(["/home/x/.sbx-denybin", "/usr/bin"]),
        "PATHEXT": ".BAT;.CMD;.COM;.EXE",
    }
    show = tmp_path / "show.py"
    show.write_text(
        f"#!{sys.executable}\nimport json, os\nprint(json.dumps(dict(os.environ)))\n",
        encoding="utf-8",
    )
    show.chmod(0o755)
    line = str(show)
    if os.name == "nt":
        line = subprocess.list2cmdline([sys.executable, line])
    shim = Path(sandbox.__file__).with_name("fence_container_env.py")
    done = subprocess.run(
        [sys.executable, "-I", "-S", str(shim), "{}", line],
        env={**os.environ, **codex},
        capture_output=True,
        text=True,
        check=True,
    )
    found = json.loads(done.stdout)
    assert not {"SBX_NONET_ACTIVE", "PIP_NO_INDEX", "GIT_SSH_COMMAND"} & found.keys()
    assert found["HTTPS_PROXY"] == codex["HTTPS_PROXY"]
    assert found["PATH"] == "/usr/bin"
    assert found["PATHEXT"] == ".COM;.EXE;.BAT;.CMD"


def test_a_servers_first_start_in_a_workspace_can_use_its_cache_folder(
    places: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its temporary and profile folders are there, which FastMCP and others need to start."""
    asked: list[list[str]] = []
    monkeypatch.setattr(
        "clio_agent.runtime.sandbox_cli._run_icacls", lambda argv: (asked.append(argv), (0, ""))[1]
    )
    details = {
        "codex": {"implementation": "elevated"},
        "net_enforcement": "env-cooperative",
        "containers": {"state": "containers_usable"},
    }
    spawn = sandbox.wrap_confined(
        *(sys.executable, ["server.py"]),
        write_roots=[places["work"]],
        profile=sandbox.PROFILE_FLEET,
        state=sandbox.SandboxResult("codex", True, "test", details),
        container=plugin_server_profile(
            places["plugin"], sys.executable, ["server.py"], workspace=str(places["work"]), own=()
        ),
    )
    try:
        cache = Path(spawn.env_overlay["FASTMCP_HOME"])
        assert cache.is_dir() and not cache.is_relative_to(places["work"])
        opened = f"*{windows_containers.capability(cache.resolve(), write=True)}:(OI)(CI)(M)"
        assert ["icacls", str(cache.resolve()), "/grant", opened, "/Q"] in asked
    finally:
        spawn.release()


def test_a_containers_python_packages_get_entries_of_their_own(tmp_path: Path) -> None:
    """``uv`` links them to its cache, so an entry on the environment does not reach them."""
    folder, cache = tmp_path / "env" / "Lib" / "site-packages", tmp_path / "cache"

    def add(name: str) -> set[str]:
        files = {f"{name}/__init__.py", f"{name}-1.dist-info/METADATA"}
        for file in files:
            for place in (cache, folder):
                (place / file).parent.mkdir(parents=True, exist_ok=True)
            (cache / file).write_text(name, encoding="utf-8")
            os.link(cache / file, folder / file)
        record = folder / f"{name}-1.dist-info" / "RECORD"
        record.write_text("".join(f"{file},,\n" for file in sorted(files)), encoding="utf-8")
        return {str(folder / file) for file in files}

    class Lists:
        given: set[str] = set()

        def readable(self, path: str, sid: str, *, own: bool) -> bool:
            return not own or path in self.given

        def let_read(self, path: str, sid: str) -> None:
            self.given.add(path)

    lists, first = Lists(), add("numbers")
    assert windows_linked_files.open_packages(tmp_path / "env", "S-1", lambda: lists) == 2
    assert lists.given == first
    assert windows_linked_files.open_packages(tmp_path / "env", "S-1", lambda: lists) == 0
    added = add("words")
    os.utime(folder, ns=(1, 1))  # as a later change of the folder
    assert windows_linked_files.open_packages(tmp_path / "env", "S-1", lambda: lists) == 2
    assert lists.given == first | added


def test_an_environments_command_is_run_by_its_python(tmp_path: Path) -> None:
    """Its starter looks up its own full path, which a container is not told."""
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    (tmp_path / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    for program in (python, scripts / "uv.exe"):
        program.write_bytes(b"MZ")
    for program in (scripts / "relay.exe", scripts / "clio-kit.exe"):  # a script behind a starter
        with zipfile.ZipFile(program, "w") as packed:
            packed.writestr("__main__.py", "")
    run = windows_containers.started_by_python
    relay = str(scripts / "relay.exe")
    assert run(relay, ["--stdio"]) == (str(python), [relay, "--stdio"])
    assert run(str(python), ["x.py"]) == (str(python), ["x.py"])
    for other in ("clio-kit.exe", "uv.exe"):  # one starts uv, and the other is no script
        program = str(scripts / other)
        assert run(program, ["x"]) == (program, ["x"])


def test_a_plugins_command_line_opens_no_closed_place(
    places: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plugin wrote the line. A script it names elsewhere is opened with its folder."""
    home, keys = places["keys"], places["keys"] / ".ssh"
    keys.mkdir()
    for file in (home / "tool.py", keys / "id"):
        file.write_text("x", encoding="utf-8")
    settings = paths.user_config_dir()
    settings.mkdir(parents=True)
    monkeypatch.setattr(read_profiles, "person_folders", lambda: (keys,))
    script = places["scratch"] / "file"
    line = [sys.executable, *map(str, (script, home / "tool.py", settings, keys, keys / "id"))]
    profile = plugin_hook_profile(places["plugin"], line, (places["work"],), places["work"])
    assert {script.parent, home / "tool.py", places["plugin"], places["work"]} <= {*profile.roots}
    assert home not in profile.roots
    assert not [r for r in profile.roots if r.is_relative_to(settings) or r.is_relative_to(keys)]


def test_a_named_closed_folder_stays_closed_in_a_folder_the_hook_is_given(
    places: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLIO's home may lie in the workspace, or in the temporary folder a hook is offered."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    settings = paths.user_config_dir()
    plugin = settings / "plugins" / "snapshots" / "mine"
    plugin.mkdir(parents=True)
    for project in (places["work"], tmp_path):
        profile = plugin_hook_profile(
            plugin, [sys.executable, str(settings)], (project, tmp_path), project
        )
        assert settings not in profile.roots and plugin in profile.roots
        spec = read_rules.profile_read_spec(replace(profile, strict=True), profile.writes or ())
        wanted = windows_containers.plan(spec, profile.writes or ())
        assert settings not in (path for path, _ in wanted.entries)
        assert plugin in wanted.reads
        assert (settings in wanted.shielded) is (project == tmp_path)


def test_a_program_outside_a_container_waits_for_the_persons_yes_before_anything_opens(
    places: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """What is opened to it there, the agent's commands can read: nothing is before the yes."""
    asked: list[list[str]] = []
    monkeypatch.setattr(
        "clio_agent.runtime.sandbox_cli._run_icacls", lambda argv: (asked.append(argv), (0, ""))[1]
    )
    account = clear_secrets.private_folder(clear_secrets.plugin_folder("notes"))
    details = {
        "codex": {"implementation": "elevated"},
        "net_enforcement": "env-cooperative",
        "containers": {"state": "containers_usable"},
    }
    line = ("git", ["status"])

    def waits() -> None:
        raise PermissionError("not answered")

    with pytest.raises(PermissionError, match="not answered"):
        sandbox.wrap_confined(
            *line,
            write_roots=[places["work"]],
            profile=sandbox.PROFILE_FLEET,
            state=sandbox.SandboxResult("codex", True, "test", details),
            handed=(account,),
            of_plugin=True,
            before_sharing=waits,
            container=plugin_server_profile(
                places["plugin"], *line, workspace=str(places["work"]), own=(account,)
            ),
        )
    assert not [argv for argv in asked if any("CodexSandbox" in word for word in argv)]


def test_an_npx_server_reads_the_packages_made_for_it_and_no_others(
    places: dict[str, Path],
) -> None:
    """They are beside each other in CLIO's cache, which is closed to what a plugin names."""
    made, others = (paths.user_cache_dir() / "npx" / name / "node_modules" for name in "ab")
    for folder in (made, others):
        (folder / "server").mkdir(parents=True)
        (folder / "server" / "main.js").write_text("x", encoding="utf-8")
    line = ("node", [str(made / "server" / "main.js"), str(others / "server" / "main.js")])
    server = partial(
        plugin_server_profile, places["plugin"], *line, workspace=str(places["work"]), own=()
    )
    cache = paths.user_cache_dir()
    opened = {root for root in server(prepared=made).roots if root.is_relative_to(cache)}
    assert opened and all(root.is_relative_to(made) for root in opened) and made in opened
    assert not [root for root in server().roots if root.is_relative_to(cache)]
