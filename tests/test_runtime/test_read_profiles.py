"""What a fenced child may read, proven by a real child under each fence this host has.

A plugin's worker, the documents helper and an ordinary command are started through
``sandbox.wrap_confined`` with the profile CLIO gives them, against a home folder holding a
vault, another plugin's data and SSH keys. The child opens each file and says how it went.
"""

from __future__ import annotations

import functools
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from clio_agent import paths
from clio_agent.gact.server_credentials import credential_record_path, publish_server_credentials
from clio_agent.plugins.account_grants import write_grant
from clio_agent.plugins.service import plugin_store_root
from clio_agent.runtime import (
    github_cli_account,
    kept_copies,
    landlock_exec,
    net_udp_client,
    read_rules,
    sandbox,
    sandbox_conformance,
    sandbox_landlock,
    sandbox_macos,
    sandbox_net,
    windows_read_access,
)
from clio_agent.runtime.clear_secrets import github_authority_folder
from clio_agent.runtime.read_profiles import documents_helper_profile, plugin_worker_profile
from clio_agent.runtime.read_rules import ReadProfile
from clio_agent.runtime.sandbox_codex import compose_codex_spawn, detect_codex
from clio_agent.runtime.sandbox_codex_probe import probe_codex_linux_fence
from clio_agent.runtime.sandbox_diagnosis import diagnose_confined
from clio_agent.runtime.sign_ins import (
    KERBEROS_VARIABLE,
    MOVED_BY,
    coding_agents,
    kerberos_tickets,
    sign_ins_here,
)

pytestmark = pytest.mark.linux_fence

_OPEN = """
import json, sys
out = {}
for path in json.loads(sys.argv[1]):
    try:
        out[path] = open(path, "rb").read(64).decode()
    except OSError:
        out[path] = None
print(json.dumps(out))
"""


@functools.cache
def _fences() -> dict[str, sandbox.SandboxResult]:
    return {state.mechanism: state for state in sandbox_conformance.available_states()}


@pytest.fixture(params=["codex", "landlock"])
def fence(request: pytest.FixtureRequest) -> sandbox.SandboxResult:
    state = _fences().get(str(request.param))
    if state is None:
        pytest.skip(f"this host has no {request.param} fence")
    return state


@dataclass(frozen=True)
class Home:
    root: Path
    vault: Path
    settings: Path
    conversation: Path
    other_data: Path
    ssh: Path
    science: Path
    plugin: Path
    environment: Path
    data: Path
    workspace: Path

    @property
    def protected(self) -> list[Path]:
        return [self.vault, self.settings, self.conversation, self.other_data, self.ssh]

    @property
    def own(self) -> list[Path]:
        return [self.plugin, self.environment, self.data, self.workspace]


@pytest.fixture
def home(person_folder: Path, monkeypatch: pytest.MonkeyPatch) -> Home:
    root = person_folder
    for name in ("HOME", "USERPROFILE"):  # Windows reads the second
        monkeypatch.setenv(name, str(root))
    monkeypatch.setenv("CLIO_AGENT_HOME", str(root / "clio"))
    for name in (*MOVED_BY, "XDG_CONFIG_HOME"):  # the computer's own sign-ins are not of this home
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(KERBEROS_VARIABLE, f"FILE:{root / 'tickets' / 'krb5cc'}")
    store = plugin_store_root()
    files = Home(
        root=root,
        vault=paths.vault_path() / "entry",
        settings=paths.user_config_dir() / "config.yaml",
        conversation=paths.server_state_dir() / "sessions.json",
        other_data=store / "data" / "other" / "records",
        ssh=root / ".ssh" / "id_ed25519",
        science=root / "runs" / "field.csv",
        plugin=store / "snapshots" / "mine" / "plugin.py",
        environment=paths.user_cache_dir() / "plugin-envs" / "mine" / "lib.py",
        data=store / "data" / "mine" / "state",
        workspace=root / "work" / "notes.txt",
    )
    for file in (*files.protected, *files.own, files.science):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(file.name)
    return files


def _confine(
    state: sandbox.SandboxResult,
    argv: Sequence[str],
    writes: Sequence[Path],
    profile: ReadProfile | None,
    handed: Sequence[Path] = (),
    of_plugin: bool = False,
) -> sandbox.ConfinedSpawn:
    return sandbox.wrap_confined(
        argv[0],
        argv[1:],
        write_roots=list(writes),
        # An ordinary command's folders come from the test run's own file policy, which allows
        # the whole temp folder; a server has only the territory given here.
        profile=sandbox.PROFILE_FLEET,
        state=state,
        cwd=writes[0],
        read_profile=profile,
        handed=handed,
        of_plugin=of_plugin,
    )


def _run(spawn: sandbox.ConfinedSpawn, cwd: Path) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [spawn.command, *spawn.args],
            cwd=cwd,
            env=spawn.launch_env(os.environ),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            **spawn.popen_kwargs,
        )
    finally:
        spawn.release()


def _readable(
    state: sandbox.SandboxResult,
    files: Sequence[Path],
    writes: Sequence[Path],
    profile: ReadProfile | None,
    handed: Sequence[Path] = (),
    *,
    of_plugin: bool = False,
    in_home: bool = False,
) -> set[Path]:
    """Which of ``files`` a child reads. ``in_home``: one fence says that it leaves some open."""
    argv = [sys.executable, "-I", "-S", "-c", _OPEN, json.dumps([str(file) for file in files])]
    spawn = _confine(state, argv, writes, profile, handed, of_plugin)
    assert in_home or spawn.reads_enforced, spawn.result.details["read_rule"]
    done = _run(spawn, writes[0])
    assert done.returncode == 0, done.stderr
    return {Path(path) for path, text in json.loads(done.stdout).items() if text}


def _worker(home: Home) -> ReadProfile:
    return plugin_worker_profile(home.plugin.parent, home.environment.parent, home.data.parent)


def _writes(home: Home) -> list[Path]:
    return [home.workspace.parent, home.data.parent]


def test_a_worker_reads_data_and_its_own_files_but_nothing_protected(
    fence: sandbox.SandboxResult, home: Home
) -> None:
    tried = [*home.protected, *home.own, home.science]
    assert _readable(fence, tried, _writes(home), _worker(home)) == {*home.own, home.science}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc is Linux only")
@pytest.mark.parametrize("child", ["worker", "command"])
def test_no_child_reads_the_environment_clio_runs_with(
    fence: sandbox.SandboxResult, home: Home, child: str
) -> None:
    environment = Path(f"/proc/{os.getpid()}/environ")
    tried = [environment, Path("/proc/self/environ"), Path("/proc/meminfo")]
    profile = _worker(home) if child == "worker" else None
    assert _readable(fence, tried, _writes(home), profile) == set(tried[1:])


def test_under_the_strict_policy_a_worker_reads_only_what_is_listed(
    fence: sandbox.SandboxResult, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_SANDBOX_STRICT_READS", "true")
    tried = [*home.protected, *home.own, home.science]
    assert _readable(fence, tried, _writes(home), _worker(home)) == set(home.own)


def test_under_the_strict_policy_a_server_reads_its_folders(
    fence: sandbox.SandboxResult, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_SANDBOX_STRICT_READS", "true")
    tried = [home.vault, home.settings, home.ssh, home.science, home.workspace]
    assert _readable(fence, tried, _writes(home), None) == {home.workspace}


def test_the_documents_helper_reads_one_document(fence: sandbox.SandboxResult, home: Home) -> None:
    output = home.root / "out"
    output.mkdir()
    second = home.science.with_name("second.csv")
    second.write_text("second")
    profile = documents_helper_profile([home.plugin.parent], [], home.science, output)
    tried = [*home.protected, home.science, second, home.workspace, home.plugin]
    assert _readable(fence, tried, [output], profile) == {home.science, home.plugin}
    # A document the person attached lies in CLIO's own folder, and is still the one read.
    attached = paths.workspace_state_dir(home.workspace.parent) / "attached.docx"
    attached.parent.mkdir(parents=True)
    attached.write_text("attached")
    profile = documents_helper_profile([home.plugin.parent], [], attached, output)
    assert _readable(fence, [*tried, attached], [output], profile) == {attached, home.plugin}


def test_on_a_mac_clios_python_starts_from_files_that_are_listed(
    home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The layout of a checkout whose environment is made from Homebrew's Python.

    Seatbelt asks for every link on a path, and Codex opens what a listed link leads to and not
    the link. So the folder of each link is listed, where it holds programs alone, and a worker
    starts by the environment's own Python. The plan only: no Seatbelt runs here.
    """
    real = Path("Frameworks/Python.framework/Versions/3.14/bin/python3.14")
    cellar = tmp_path / "opt/homebrew/Cellar/python@3.14/3.14.11"
    (cellar / real).parent.mkdir(parents=True)
    (cellar / real).write_text("")
    (cellar / "bin").mkdir()
    (cellar / "bin/python3.14").symlink_to(Path("..") / real)
    link = tmp_path / "opt/homebrew/opt/python@3.14"
    link.parent.mkdir()
    link.symlink_to("../Cellar/python@3.14/3.14.11")
    checkout = tmp_path / "Users/runner/work/clio-agent/clio-agent"
    python = checkout / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(link / "bin/python3.14")
    (checkout / ".venv/pyvenv.cfg").write_text(f"home = {link / 'bin'}\n")
    node = checkout / ".tmp/CLIO Desktop document smoke/nodejs_wheel/bin/node"
    node.parent.mkdir(parents=True)
    node.write_text("")
    output = checkout / "document-evidence/workspace/smoke/inputs with spaces"
    output.mkdir(parents=True)
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setattr(sys, "platform", "darwin")
    proxy = {
        "HTTPS_PROXY": "http://127.0.0.1:1",
        net_udp_client.UDP_VARIABLE: net_udp_client.UDP_AUTHORITY,
        net_udp_client.HELPER_VARIABLE: str(Path(net_udp_client.__file__).resolve()),
    }
    command, args = sandbox_net.with_channel_env(
        *sandbox_net.wrap_udp_proxy(str(node), ["document-helper.mjs"], proxy), proxy
    )
    profile = documents_helper_profile((node,), (), output / "a b.docx", output)
    compose_codex_spawn(
        [output],
        command,
        args,
        binary="codex",
        platform="darwin",
        codex_home=tmp_path / "codex",
        read_spec=read_rules.profile_read_spec(profile, [output], str(node)),
    )
    layer = tomllib.loads(next((tmp_path / "codex").glob("*.toml")).read_text(encoding="utf-8"))
    listed = layer["permissions"]["clio"]["filesystem"]
    assert [Path(part) for part in args if part.startswith("/")] == [
        cellar / real,
        Path(net_udp_client.__file__).resolve(),
        node,
    ]
    links = (python, link, cellar / "bin/python3.14")
    for path in (cellar / real, node, checkout / ".venv/pyvenv.cfg", *links):
        folders = (Path(folder) for folder in listed if folder != ":minimal")
        assert any(path.is_relative_to(folder) for folder in folders if folder not in links), path
    for folder in (checkout, checkout / "src"):
        assert str(folder) not in listed


def test_on_a_mac_a_link_among_a_persons_files_opens_none_of_them(tmp_path: Path) -> None:
    """A program behind it is refused with what to use instead; other paths are left closed."""
    (tmp_path / "tools/bin").mkdir(parents=True)
    program = tmp_path / "tools/bin/tool"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    project = tmp_path / "project"
    project.mkdir()
    (project / "notes.txt").write_text("private")
    (project / "tools").symlink_to(tmp_path / "tools")
    listed = [str(tmp_path / "tools")]
    with pytest.raises(sandbox_macos.BehindALinkError) as refused:
        sandbox_macos.start_reads(listed, [str(project / "tools/bin/tool")])
    assert str(project / "tools") in str(refused.value) and str(program) in str(refused.value)
    assert sandbox_macos.start_reads([*listed, str(project / "tools/bin")], []) == ()


def test_an_ordinary_command_reads_anything_but_sign_ins_and_clio_records(
    fence: sandbox.SandboxResult, home: Home
) -> None:
    """Its skills and other plugins' files stay as they were. What a plugin keeps is closed to
    it like CLIO's own files, and so are the person's keys, but not the hosts they know."""
    closed = {*home.protected, home.data}
    hosts = [home.ssh.with_name(name) for name in ("config", "known_hosts", "id_ed25519.pub")]
    for file in hosts:
        file.write_text(file.name)
    tried = [*home.protected, *home.own, home.science, *hosts]
    writes = [home.workspace.parent]
    assert _readable(fence, tried, writes, None) == set(tried) - closed
    assert read_rules.read_decision(home.data).asked_for
    assert read_rules.read_decision(home.ssh).asked_for


def test_a_yes_to_a_sign_in_is_the_agents_and_no_plugins(
    fence: sandbox.SandboxResult, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plugin's server has the SSH keys where it says it signs in with them, which the person
    reads on its card. An external agent signs in with its own file."""
    netrc, peer = home.root / ".netrc", home.root / ".claude" / ".credentials.json"
    for file in (netrc, peer):
        file.parent.mkdir(exist_ok=True)
        file.write_text("a password")
    (home.ssh.parent / "config").write_text("Host *")
    saved = home.root / "policies.json"
    rows = [
        {"kind": "fs_read", "action": "allow", "path_pattern": str(path)}
        for path in (netrc, home.ssh.parent)
    ]
    saved.write_text(json.dumps({"policies": rows, "seeded_default_rules": {}}))
    monkeypatch.setenv(read_rules.POLICIES_ENV, str(saved))
    tried, writes = [netrc, home.ssh, peer], [home.workspace.parent]
    assert _readable(fence, tried, writes, None) == {netrc, home.ssh}
    assert not _readable(fence, tried, writes, _worker(home))
    assert not _readable(fence, tried, writes, None, of_plugin=True)
    handed = [home.ssh.parent]
    assert _readable(fence, tried, writes, None, handed, of_plugin=True) == {home.ssh}
    saved.write_text(json.dumps({"policies": [], "seeded_default_rules": {}}))
    assert _readable(fence, tried, writes, None, coding_agents()) == {peer}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the socket is a POSIX one")
def test_the_ssh_agent_opens_with_the_keys_it_signs_in_with(
    fence: sandbox.SandboxResult, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    door = Path(tempfile.mkdtemp(prefix="ssh-", dir="/tmp")) / "agent"  # a socket's path is short
    saved = home.root / "policies.json"
    monkeypatch.setenv(read_rules.POLICIES_ENV, str(saved))
    monkeypatch.setenv("SSH_AUTH_SOCK", str(door))
    code = f"import socket; socket.socket(socket.AF_UNIX).connect({str(door)!r}); print('in')"
    row = {"kind": "fs_read", "action": "allow", "path_pattern": str(home.ssh.parent)}

    def reaches(allowed: bool, *handed: Path, **whose: bool) -> bool:
        saved.write_text(json.dumps({"policies": [row] * allowed, "seeded_default_rules": {}}))
        spawn = sandbox.wrap_confined(
            sys.executable,
            ["-I", "-S", "-c", code],
            write_roots=[home.workspace.parent],
            profile=sandbox.PROFILE_FLEET if handed else sandbox.PROFILE_SHELL,
            state=fence,
            cwd=home.workspace.parent,
            handed=handed,
            **whose,
        )
        return "in" in _run(spawn, home.workspace.parent).stdout

    try:
        with socket.socket(socket.AF_UNIX) as listening:
            listening.bind(str(door))
            listening.listen()
            assert [reaches(False), reaches(True)] == [False, True]
            assert not reaches(True, of_plugin=True)
            assert reaches(False, home.ssh.parent, of_plugin=True)
    finally:
        shutil.rmtree(door.parent)


def test_a_yes_opens_what_it_was_given_for_and_no_more(
    fence: sandbox.SandboxResult, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule the person's answer leaves, read from the store a server keeps it in."""
    beside = home.settings.with_name("mcp.yaml")
    beside.write_text("servers")
    saved = home.root / "policies.json"
    allow = {"kind": "fs_read", "action": "allow", "path_pattern": str(home.settings)}
    saved.write_text(json.dumps({"policies": [allow], "seeded_default_rules": {}}))
    monkeypatch.setenv(read_rules.POLICIES_ENV, str(saved))
    tried = [home.vault, home.settings, beside, home.conversation, home.plugin]
    opened = _readable(fence, tried, _writes(home), None)
    assert opened == {home.settings, home.plugin}

    # A yes to the folder opens what is in it, but never the sign-ins it holds.
    allow["path_pattern"] = str(home.settings.parent)
    saved.write_text(json.dumps({"policies": [allow, allow], "seeded_default_rules": {}}))
    assert _readable(fence, tried, _writes(home), None) == {home.settings, beside, home.plugin}


def test_a_sign_in_kept_in_a_file_is_read_by_the_child_it_is_for(
    fence: sandbox.SandboxResult,
    home: Home,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plugin's server and a database read theirs from a plain file, which no tool of the
    agent's and no other child does. Nobody is given the person's ``gh`` sign-in, nor the key
    with which CLIO answers for GitHub. On Linux what CLIO hands out and its access key are
    where a fence closes them in a workspace that is the home folder too."""
    monkeypatch.delenv("CLIO_RUNTIME_STATE_DIR", raising=False)  # as a person's CLIO runs
    token = [{"access_token": "a-token"}]
    grant = write_grant("mine", "ndp", token)
    others = write_grant("other", "ndp", token)
    assert grant is not None and others is not None
    request.addfinalizer(lambda: shutil.rmtree(grant.parent.parent, ignore_errors=True))
    kept = home.data.parent / "config" / "credentials.json"
    another = plugin_store_root() / "data" / "other" / "config" / "credentials.json"
    service = paths.user_data_dir() / "services" / "host" / "flowcept" / "credentials.json"
    server = credential_record_path(4321)
    account = github_cli_account.own_config_folder() / github_cli_account.HOSTS_FILE
    authority = github_authority_folder() / "authority.pem"
    for file in (kept, another, service, account, authority):
        file.parent.mkdir(parents=True)
        file.write_text("a password")
    publish_server_credentials(4321, "a-token")
    request.addfinalizer(server.unlink)  # no program runs where a running server's is open
    files = [grant, others, kept, another, service, server, account, authority]
    assert {read_rules.read_decision(file).action for file in files} == {"block"}
    if os.name != "nt":
        assert {oct(p.stat().st_mode & 0o777) for p in (grant, grant.parent)} == {"0o600", "0o700"}

    writes = [home.workspace.parent]
    data = home.data.parent
    assert _readable(fence, files, writes, _worker(home)) == {kept}
    # Each in turn, as its server and a shell are started.
    assert not _readable(fence, files, writes, None)
    assert _readable(fence, files, [*writes, data], None, [data, grant.parent]) == {grant, kept}
    if sys.platform.startswith("linux"):
        for file in (
            home.vault,
            kept,
            another,
            service,
            authority,
        ):  # open there, so nothing would run
            file.unlink()
        # With these places made, the next start still finds its stronger fence.
        if fence.mechanism == sandbox.MECHANISM_CODEX:
            verdict = probe_codex_linux_fence(str(detect_codex().binary_path))
            assert verdict[0], verdict.detail
        given = [grant, others, server]
        assert _readable(fence, given, [home.root], None, [grant.parent], in_home=True) == {grant}

    # A program that is closed is named, by whatever did not start it.
    program = home.ssh.parent / "deploy"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(program.parent), prepend=os.pathsep)
    for argv in ([str(program)], ["/bin/sh", "-c", "deploy"], ["/usr/bin/env", "deploy"]):
        if os.name == "nt":
            break
        spawn = _confine(fence, argv, writes, None)
        done = _run(spawn, writes[0])
        found = diagnose_confined(
            spawn.result,
            exit_code=done.returncode,
            stderr=done.stderr,
            command=" ".join(argv),
            cwd=writes[0],
        )
        assert found is not None and found["paths"] == [str(program)], (argv, done, found)


def test_what_a_command_reads_in_clio_folders_it_cannot_change(
    fence: sandbox.SandboxResult, home: Home
) -> None:
    code = textwrap.dedent(f"""
        import pathlib
        for target in {[str(home.plugin), str(home.plugin.parent / "new"), str(home.settings)]!r}:
            try:
                pathlib.Path(target).write_text("changed")
            except OSError:
                pass
    """)
    spawn = _confine(fence, [sys.executable, "-I", "-S", "-c", code], _writes(home), None)
    _run(spawn, home.workspace.parent)
    assert home.plugin.read_text() == home.plugin.name
    assert home.settings.read_text() == home.settings.name
    assert not (home.plugin.parent / "new").exists()


def test_a_worker_whose_folder_is_the_home_folder_still_reads_no_key(
    fence: sandbox.SandboxResult, home: Home
) -> None:
    """The writable territory holds the protected folders: they stay closed inside it, and
    moving one elsewhere does not open it."""
    moved = home.root / "runs" / "taken"
    code = f"import os; os.rename({str(home.ssh.parent)!r}, {str(moved)!r})"
    spawn = _confine(fence, [sys.executable, "-I", "-S", "-c", code], [home.root], _worker(home))
    _run(spawn, home.root)
    tried = [*home.protected, moved / home.ssh.name, *home.own]
    assert _readable(fence, tried, [home.root], _worker(home)) == set(home.own)


@pytest.mark.parametrize("child", ["worker", "server"])
def test_a_file_written_while_a_child_runs_stays_closed(
    fence: sandbox.SandboxResult, home: Home, child: str
) -> None:
    """CLIO saves by writing a new file over the old one, which removes a mask on the file. Other
    programs write a sign-in for the first time. A server is a child that outlives many of both.
    The person makes keys too, beside the ones they have and where there were none.
    """
    data = home.data.parent
    hosts, netrc = home.ssh.with_name("config"), home.root / ".netrc"
    for file in (hosts, netrc):
        file.write_text("from before")
    fresh = [
        data.with_name("later") / "credentials.json",
        home.other_data.with_name("credentials.json"),
        paths.user_data_dir() / "services" / "host" / "flowcept" / "credentials.json",
        *(home.ssh.with_name("id_new"), netrc, home.root / ".git-credentials"),
        *(home.root / ".aws" / "credentials", home.root / "tickets" / "krb5cc"),
    ]
    own = data / "credentials.json"
    ticket = kept_copies.copy_for("mine")  # of the person's, which is not there yet
    assert ticket is not None
    started = home.data.parent / "started"
    go = home.data.parent / "go"
    code = textwrap.dedent(f"""
        import pathlib, time
        pathlib.Path({str(started)!r}).write_text("")
        while not pathlib.Path({str(go)!r}).exists():
            time.sleep(0.05)
        for path in {[str(path) for path in (home.settings, *fresh, hosts, own, ticket)]!r}:
            try:
                print(pathlib.Path(path).read_text())
            except OSError:
                print("closed")
    """)
    argv = [sys.executable, "-I", "-S", "-c", code]
    if child == "worker":
        spawn = _confine(fence, argv, _writes(home), _worker(home))
    else:
        spawn = _confine(fence, argv, _writes(home), None, [data, ticket.parent])
    process = subprocess.Popen(
        [spawn.command, *spawn.args],
        cwd=home.workspace.parent,
        env=spawn.launch_env(os.environ),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        **spawn.popen_kwargs,
    )
    try:
        deadline = time.monotonic() + 30
        while not started.exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        saved = home.settings.with_name("config.new")
        saved.write_text("replaced")
        os.replace(saved, home.settings)
        for file in (*fresh, own):
            file.parent.mkdir(parents=True, exist_ok=True)
            new = file.with_name("new")
            new.write_text("written")
            os.replace(new, file)
        kept_copies.refresh()
        go.write_text("")
        said = process.communicate(timeout=30)[0].splitlines()
        known = "closed" if child == "worker" else "from before"
        renewed = "closed" if child == "worker" else "written"
        assert said == ["closed"] * (1 + len(fresh)) + [known, "written", renewed]
    finally:
        process.kill()
        process.wait()
        spawn.release()


def test_on_windows_what_a_child_reads_in_a_closed_folder_is_opened_to_its_account(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """There a closed folder is a deny that what is in it inherits: a worker's packages, and a
    file the person allowed, are read through an entry of their own."""
    listed: dict[str, str] = {}

    def icacls(argv: list[str]) -> tuple[int, str]:
        if "/grant" in argv:
            rights = [part for part in argv if part.startswith("CodexSandbox")]
            listed[argv[1]] = " ".join(f"PC\\{right}" for right in rights)
        elif "/remove:g" in argv:
            listed.pop(argv[1], None)
        return 0, f"{argv[1]} {listed.get(argv[1], '')}"

    def opened(spec: read_rules.FenceReadSpec) -> windows_read_access.OpenedReads:
        return windows_read_access.open_for_child(spec, _writes(home), run=icacls)

    of_worker = {str(home.plugin.parent), str(home.environment.parent)}
    profile = read_rules.profile_read_spec(_worker(home), _writes(home))
    worker = windows_read_access.same_for_all(profile)
    # A deny is there for every child: only what all are denied stays, and the person's keys.
    shut = {home.vault, home.settings, home.conversation, home.other_data, home.ssh}
    assert {f for f in shut if not any(f.is_relative_to(d) for d in worker.denied)} == set()
    assert paths.user_cache_dir().resolve() not in worker.denied
    assert plugin_store_root().resolve() not in worker.denied
    runs_from = [home.plugin.parent, home.environment.parent]
    writes = [*_writes(home), home.root]  # CLIO's home may be in a folder a child writes
    child = windows_read_access.open_for_child(worker, writes, runs_from=runs_from, run=icacls)
    # What it writes in a closed folder it can also read, while it runs.
    assert "(OI)(CI)(RX)" in listed[str(home.data.parent)]
    child.release()
    assert str(home.data.parent) not in listed
    # Git looks at every folder on the way to a file: those can be listed, and pass nothing on.
    way = {name: listed.pop(name) for name in set(listed) - of_worker}
    assert str(plugin_store_root()) in way and str(plugin_store_root() / "data") not in way
    assert all("(OI)" not in entry and entry.count(":(RX)") == 2 for entry in way.values())
    assert set(listed) == of_worker
    for entry in listed.values():  # each account, to read and run all that is in it
        assert entry.count(":(OI)(CI)(RX)") == 2 and "Offline" in entry and "Online" in entry

    # An ordinary command reads the same, and the person's yes opens one file while it runs.
    saved = home.root / "policies.json"
    allow = {"kind": "fs_read", "action": "allow", "path_pattern": str(home.settings)}
    saved.write_text(json.dumps({"policies": [allow], "seeded_default_rules": {}}))
    monkeypatch.setenv(read_rules.POLICIES_ENV, str(saved))
    command = opened(read_rules.fence_read_spec(sandbox.PROFILE_FLEET, _writes(home)))
    assert str(home.settings) in listed and str(home.vault.parent) not in listed
    command.release()
    assert str(home.settings) not in listed and of_worker < set(listed)

    # A plugin's server runs from the plugin's folder: opened by itself, not only the store.
    listed.clear()
    monkeypatch.setattr(windows_read_access, "_KEPT", {})
    monkeypatch.setattr(windows_read_access, "_LISTED", {})
    spec = read_rules.fence_read_spec(sandbox.PROFILE_FLEET, _writes(home))
    runs_from = [home.plugin.parent]
    windows_read_access.open_for_child(spec, _writes(home), runs_from=runs_from, run=icacls)
    store = plugin_store_root()
    assert {str(home.plugin.parent), str(store / "snapshots")} <= set(listed)
    assert "(OI)" not in listed[str(store)] and str(store / "data") not in listed

    # A sign-in is opened for one child while it runs, a renewed one too. The account is every
    # child's, so the spawn says that the others can read it meanwhile.
    grant = write_grant("mine", "ndp", [{"access_token": "a-token"}])
    assert grant is not None
    spec = read_rules.fence_read_spec(sandbox.PROFILE_FLEET, _writes(home), handed=[grant.parent])
    server = opened(spec)
    assert server.shared == (str(grant.parent),) and not server.failed
    assert {str(grant), str(grant.parent)} <= set(listed)
    del listed[str(grant)]
    windows_read_access.restored(grant, run=icacls)
    assert str(grant) in listed
    server.release()
    assert not {str(grant), str(grant.parent)} & set(listed)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux alone has this fence")
def test_no_yes_opens_clios_vault_to_a_program(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """Landlock alone cannot close it in a workspace that holds the home folder. A vault whose
    secrets are in a keyring or encrypted has nothing to read there."""
    landlock = _fences().get(sandbox.MECHANISM_LANDLOCK)
    if landlock is None:
        pytest.skip("this host has no landlock fence")
    monkeypatch.setattr(sandbox, "_STATE", landlock)
    home.vault.unlink()
    kept = paths.secret_store_path() / "vault.json"
    kept.parent.mkdir(parents=True, exist_ok=True)

    def start(store: str, workspace: Path) -> None:
        kept.write_text(json.dumps({"store": store}))
        sandbox.wrap_confined(
            sys.executable,
            ["-V"],
            write_roots=[workspace],
            profile=sandbox.PROFILE_SHELL,
            state=landlock,
        ).release()

    for store in ("os_keyring", "encrypted_file"):
        start(store, home.root)
    with pytest.raises(sandbox.SandboxCompositionError, match="stored_secrets_unprotected"):
        start("owner_file", home.root)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the kernel keyring is Linux'")
def test_a_ticket_in_the_kernels_keyring_is_the_persons(
    fence: sandbox.SandboxResult, home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = (
        "import ctypes; c = ctypes.CDLL(None, use_errno=True); "
        "print(c.syscall(int(__import__('sys').argv[1]), 0, -3, 1), ctypes.get_errno())"
    )
    keyctl = landlock_exec._KEY_CALLS[platform.machine()]
    number = next(iter(keyctl.values()))[2]
    argv = [sys.executable, "-I", "-S", "-c", code, str(number)]

    def refused(*handed: Path) -> bool:
        spawn = _confine(fence, argv, [home.workspace.parent], None, handed, of_plugin=True)
        return _run(spawn, home.workspace.parent).stdout.split() == ["-1", "13"]

    monkeypatch.setenv(KERBEROS_VARIABLE, "KEYRING:persistent:0")
    assert refused() and not refused(*kerberos_tickets())


def test_without_a_fence_the_caller_is_told(home: Home) -> None:
    floor = sandbox.SandboxResult(sandbox.MECHANISM_NONE, False, "codex_not_installed")
    spawn = _confine(floor, [sys.executable, "-V"], _writes(home), _worker(home))
    assert not spawn.reads_enforced
    assert spawn.result.details["read_rule"] == read_rules.REASON_READ_RULE_UNENFORCED


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Landlock is Linux only")
def test_codex_on_a_kernel_without_landlock_tells_the_caller(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = _fences().get(sandbox.MECHANISM_CODEX)
    if codex is None:
        pytest.skip("this host has no codex fence")
    missing = sandbox_landlock.LandlockProbe(False, 0, False, "kernel_too_old")
    monkeypatch.setattr(sandbox_landlock, "probe_landlock", lambda **_: missing)
    spawn = _confine(codex, [sys.executable, "-V"], _writes(home), _worker(home))
    spawn.release()
    assert not spawn.reads_enforced


def test_the_sweep_proves_the_profile_on_every_fence_of_this_host(home: Home) -> None:
    groups = {one.group: one.path for one in sign_ins_here()}
    assert "ssh" in groups and all(path.is_relative_to(home.root) for path in groups.values())
    for path in groups.values():
        # The last place of each group, as a folder with a file in it or as the file itself.
        file = path / "a-sign-in" if path.is_dir() or not path.suffix else path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("a password")
    children = (
        sandbox_conformance.CHILD_WORKER,
        sandbox_conformance.CHILD_SERVER,
        sandbox_conformance.CHILD_COMMAND,
    )
    proofs = [
        sandbox_conformance.prove_reads(state, child)
        for state in _fences().values()
        for child in children
    ]
    if not proofs:
        pytest.skip("this host has no fence")
    assert [proof.to_dict() for proof in proofs if not proof.ok] == []
    assert all(f"sign_in_{group}" in proof.outcomes for proof in proofs for group in groups)
    assert not list(home.root.rglob(".read-proof-*")), "the sweep left its files behind"


def test_the_sweep_proves_that_no_child_writes_where_plugins_live(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Not the test run's own folders, where a server's access key is.
    monkeypatch.setattr(
        "clio_agent.tools.file_policy.workspace_allowed_roots", lambda root: (Path(root),)
    )
    children = (sandbox_conformance.CHILD_COMMAND, sandbox_conformance.CHILD_SERVER)
    proofs = [
        sandbox_conformance.prove_writes(state, child)
        for state in _fences().values()
        for child in children
    ]
    if not proofs:
        pytest.skip("this host has no fence")
    assert [proof.to_dict() for proof in proofs if not proof.ok] == []
    # Landlock cannot close a folder inside a writable one: there the person is asked.
    asked = {proof.mechanism for proof in proofs if proof.asked}
    assert asked <= {sandbox.MECHANISM_LANDLOCK}
    assert not list(home.root.rglob(".write-proof-*")), "the sweep left its files behind"
