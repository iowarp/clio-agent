"""The agent's real ``gh`` and Git use GitHub from inside each fence, and never have the token.

GitHub is a stand-in on this computer behind a site proxy (:mod:`tests.fixtures.github_standin`).
"""

from __future__ import annotations

import functools
import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from clio_agent.runtime import (
    github_cli_account,
    github_forward,
    net_chokepoint,
    read_rules,
    sandbox,
    sandbox_conformance,
    sandbox_diagnosis,
    sandbox_outside,
)
from clio_agent.runtime.command_environment import command_environ
from clio_agent.runtime.session_scratch import socket_safe_dir
from tests.fixtures.github_standin import REPOSITORY, GitHub, git, github_standin

pytestmark = [
    pytest.mark.linux_fence,
    pytest.mark.skipif(os.name == "nt", reason="the commands are a POSIX shell's"),
    pytest.mark.skipif(shutil.which("gh") is None, reason="needs the real gh"),
]
TOKEN = "ghu_" + "RealTokenOfThePerson" * 2
SITE = f"https://github.com/{REPOSITORY}"


@functools.cache
def _fences() -> dict[str, sandbox.SandboxResult]:
    return {state.mechanism: state for state in sandbox_conformance.available_states()}


@pytest.fixture
def github(person_folder: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[GitHub]:
    """The person's home, and a GitHub that their CLIO and nobody else is signed in to."""
    for name in [name for name in os.environ if name.startswith(("GH_", "GITHUB_", "GIT_"))]:
        monkeypatch.delenv(name)
    for name in ("XDG_CONFIG_HOME", "NO_PROXY", "no_proxy", "https_proxy", "SSL_CERT_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(person_folder))
    monkeypatch.setenv("CLIO_AGENT_HOME", str(person_folder / "clio"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    (person_folder / ".gitconfig").write_text("[user]\nname=Ada\nemail=ada@example.org\n")
    with github_standin(person_folder / "github", TOKEN) as standin:
        monkeypatch.setenv("HTTPS_PROXY", standin.proxy)
        # The stand-in listens in this process, where only CLIO's own servers do otherwise.
        monkeypatch.setattr(net_chokepoint, "_reaches_clio_listener", lambda _upstream: False)
        monkeypatch.setenv("SSL_CERT_FILE", str(standin.certificates))
        for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
            monkeypatch.delenv(name, raising=False)
        yield standin
    github_cli_account.drop_account()
    net_chokepoint.shutdown_chokepoint()


def allow_reading(policies: Path, *files: Path) -> None:
    """Keep the person's yes to each of ``files``, and no other, where a server keeps it."""
    rows = [{"kind": "fs_read", "action": "allow", "path_pattern": str(file)} for file in files]
    policies.write_text(json.dumps({"policies": rows, "seeded_default_rules": {}}))


def diagnosed(
    agent: Agent, command: str, done: subprocess.CompletedProcess[str]
) -> dict[str, object]:
    """What the shell tool adds to the result of ``command``."""
    found = sandbox_diagnosis.diagnose_confined(
        agent.confinement,
        exit_code=done.returncode,
        stderr=done.stderr,
        stdout=done.stdout,
        command=command,
        cwd=agent.workspace,
    )
    assert found is not None, done
    return found


class Agent:
    """Runs the agent's commands in its workspace, as the shell tool starts them."""

    def __init__(self, fence: str, workspace: Path) -> None:
        self.fence, self.workspace = fence, workspace
        self.confinement: sandbox.SandboxResult | None = None
        self.temporary = workspace / ".tmp"
        self.temporary.mkdir(parents=True)
        # Short enough for a socket's path, as every shell's temporary folder is.
        self.variables = {"TMPDIR": str(socket_safe_dir(self.temporary))}

    def spawn(self, command: str) -> sandbox.ConfinedSpawn:
        argv = ["/bin/sh", "-c", command]
        if self.fence == "outside":
            return sandbox_outside.spawn(argv[0], argv[1:], "allowed", github=True)
        return sandbox.wrap_confined(
            argv[0],
            argv[1:],
            write_roots=[self.workspace],
            profile=sandbox.PROFILE_FLEET,
            state=_fences()[self.fence],
            cwd=self.workspace,
            github=True,
        )

    def run(self, command: str) -> subprocess.CompletedProcess[str]:
        spawn = self.spawn(command)
        self.confinement = spawn.result
        env = spawn.launch_env({**command_environ(None), **self.variables})
        try:
            return subprocess.run(
                [spawn.command, *spawn.args],
                cwd=self.workspace,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
                start_new_session=True,
                **spawn.popen_kwargs,
            )
        finally:
            spawn.release()

    def does(self, command: str) -> str:
        done = self.run(command)
        assert done.returncode == 0, f"{command}\n{done.stdout}\n{done.stderr}"
        return done.stdout


@pytest.fixture(params=["codex", "landlock", "outside"])
def agent(request: pytest.FixtureRequest, person_folder: Path) -> Agent:
    if request.param != "outside" and request.param not in _fences():
        pytest.skip(f"this host has no {request.param} fence")
    return Agent(str(request.param), person_folder / "work")


def test_gh_and_git_work_with_a_sign_in_they_never_have(github: GitHub, agent: Agent) -> None:
    github_cli_account.hold_account(TOKEN, "ada")

    assert json.loads(agent.does("gh api user"))["login"] == "ada"
    agent.does(f"gh repo clone {REPOSITORY} one && git clone -q {SITE} two")
    assert (agent.workspace / "one" / "notes.md").read_text() == "first\n"
    big = agent.workspace / "two" / "field.bin"
    big.write_bytes(os.urandom(3_000_000))  # over Git's post buffer, so sent in chunks
    agent.does(
        "cd two && git checkout -qb more && git add . && git commit -qm more && git push -q -u origin more"
    )
    assert git("rev-parse", "more", cwd=github.repository) == git(
        "rev-parse", "HEAD", cwd=agent.workspace / "two"
    )
    agent.does("cd one && git fetch -q && git rev-parse origin/more")
    said = agent.does("cd two && gh pr create --title Field --body 'All of it' --head more")
    assert f"{SITE}/pull/1" in said and github.pulls[0]["title"] == "Field"
    assert "Field" in agent.does("cd two && gh pr view 1")
    agent.does("cd one && gh pr checkout 1 && test -f field.bin")
    upload = f"https://uploads.github.com/repos/{REPOSITORY}/releases/1/assets?name=field.bin"
    agent.does(f"gh api -X POST '{upload}' --input two/field.bin")
    assert github.uploaded == big.read_bytes()

    hosts = {row.split()[0] for row in github.signed_in()}
    assert hosts == {"github.com", "api.github.com", "uploads.github.com"}
    assert not any(github_cli_account.PLACEHOLDER in said for _, _, said in github.asked)

    # Whatever prints a sign-in prints the placeholder, and it is nowhere to be read.
    fill = "printf 'protocol=https\\nhost=github.com\\n\\n'"
    told = agent.does(
        f"env; gh auth token; gh auth status; {fill} | gh auth git-credential get;"
        f" {fill} | git credential fill; cat $GH_CONFIG_DIR/*.yml; git config --list"
    )
    assert github_cli_account.PLACEHOLDER in told and TOKEN not in told
    home = agent.workspace.parent
    found = agent.run(f"grep -rlaF {TOKEN[4:]} {home}/clio {home}/work {home}/.* /proc/*/environ")
    assert found.stdout == ""
    kept = home / "clio" / "config" / "storage-auth" / "github-tls" / "authority.pem"
    assert kept.stat().st_mode & 0o077 == 0
    if agent.fence != "outside":
        assert agent.run(f"cat {kept}").returncode != 0
    # Another program of this computer that finds the port has nothing to show there.
    done = agent.run(
        "door=$(git config http.https://github.com/.proxy | sed 's/.*@//');"
        f" git -c http.https://github.com/.proxy=http://clio:guess@$door ls-remote {SITE}"
    )
    assert done.returncode != 0 and "403" in done.stderr, done
    if agent.fence == "codex":  # its programs all end with the command, this endpoint among them
        return
    assert '"login"' in agent.does("(sleep 1; gh api user) &")  # left running, it still works
    for _ in range(50):
        if not list((agent.temporary / ".clio-gh").glob("*/s")):
            return
        time.sleep(0.1)
    pytest.fail("the endpoint outlives the command")


def test_a_refused_sign_in_is_said_and_not_handed_out(
    github: GitHub, agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    github_cli_account.hold_account("ghu_" + "EndedTokenOfThePerson" * 2, "ada")
    for command in ("gh api user", f"git clone {SITE} one"):
        done = agent.run(command)
        assert done.returncode != 0 and "Link GitHub again" in done.stdout + done.stderr, done
    problem = github_forward.last_problem()
    assert problem is not None and problem.reason == "github_sign_in_refused"

    # The person's own Git sign-in reaches what the link does not. They are asked before it is
    # used, as for a command that reads its file, and no command sees it from here either.
    (home := agent.workspace.parent).joinpath(".gitconfig").write_text(
        "[credential]\nhelper=store\n[user]\nname=Ada\nemail=ada@example.org\n"
    )
    (home / ".git-credentials").write_text(f"https://ada:{TOKEN}@github.com\n")
    github_cli_account.forget_asked("github.com")
    monkeypatch.setenv(read_rules.POLICIES_ENV, str(home / "policies.json"))
    if agent.fence != "outside":
        clone = f"git clone -q {SITE} one"
        boundary = diagnosed(agent, clone, agent.run(clone))
        assert boundary["request_roots"] == [str(home / ".git-credentials")], boundary
        allow_reading(home / "policies.json", home / ".git-credentials")
    agent.does(
        f"git clone -q {SITE} one && cd one && git commit -q --allow-empty -m x && git push -q"
    )
    fill = "printf 'protocol=https\\nhost=github.com\\n\\n' | git credential fill"
    if agent.fence != "outside":
        allow_reading(home / "policies.json")
        assert agent.run(f"cat {home}/.git-credentials").returncode != 0
    assert TOKEN not in agent.does(fill)

    # CLIO answers no more: gh says so.
    github_cli_account.hold_account(TOKEN, "ada")
    spawn = agent.spawn("sleep 1; gh api user")
    net_chokepoint.shutdown_chokepoint()
    done = subprocess.run(
        [spawn.command, *spawn.args],
        cwd=agent.workspace,
        env=spawn.launch_env({**command_environ(None), **agent.variables}),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode != 0 and "only CLIO has the GitHub sign-in" in done.stderr, done
    spawn.release()


def test_another_program_does_not_get_the_agents_account(github: GitHub, agent: Agent) -> None:
    """A server of the person's keeps their own ``gh``, whose file neither reads any more."""
    if agent.fence == "outside":
        pytest.skip("a program outside the fence is the person's own")
    github_cli_account.hold_account("ghu_" + "LinkOfClioItself" * 2, "ada")
    own = agent.workspace.parent / ".config" / "gh"
    own.mkdir(parents=True)
    (own / "hosts.yml").write_text(f"github.com:\n    oauth_token: {TOKEN}\n    user: ada\n")
    assert read_rules.read_decision(own / "hosts.yml").action == "block"
    spawn = sandbox.wrap_confined(
        "/bin/sh",
        ["-c", f"cat {own}/hosts.yml; gh auth token; gh api user"],
        write_roots=[agent.workspace],
        profile=sandbox.PROFILE_FLEET,
        state=_fences()[agent.fence],
        cwd=agent.workspace,
    )
    done = subprocess.run(
        [spawn.command, *spawn.args],
        cwd=agent.workspace,
        env=spawn.launch_env({**os.environ, **agent.variables}),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    spawn.release()
    assert '"login"' in done.stdout and TOKEN not in done.stdout + done.stderr, done
    assert all(github.opens(said) for _, _, said in github.asked)
