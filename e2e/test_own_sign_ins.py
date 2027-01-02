"""Journey: the agent pushes with the person's own sign-ins, after they said yes.

The person's Git signs in to a host of theirs with what is in ``~/.netrc``, and to another over
ssh with a key in ``~/.ssh``. Neither is there for the agent: its push fails, and it is told
which file the sandbox closed and how to ask for it. Until the person says yes, nothing the
agent runs finds the password or the key anywhere. They are asked in plain words, once for each,
and the same push then works. What they allowed in one conversation is closed in the next, a no
reaches the agent, and a script's run goes by its setting for questions nobody is there to answer.

Real Git and ssh, a Git host and an sshd on this computer, in the fence of this computer and in
Linux's second one.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import BUSY, MODEL_ID, Clio, part_text, tool_turn, wait_for, walk_parts

from clio import LMStudio, Network, Sandbox, UnattendedTrust
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent
from tests.fixtures.github_standin import (
    OTHER_HOST,
    REPOSITORY,
    GitHub,
    git,
    github_standin,
    ssh_host,
)

pytestmark = pytest.mark.e2e

PASSWORD = "the-password-of-the-person-on-their-git-host"
#: The question about a workspace in which the sandbox cannot close them.
BESIDE = "workspace_beside_sign_ins"
SUMMARY = {
    "web": "Allow reading your saved sign-ins for other hosts (~/.netrc)?",
    "ssh": "Allow reading your SSH keys (~/.ssh)?",
}


@contextmanager
def _network_allowed(clio: Clio) -> Iterator[None]:
    """The person lets the agent reach the two hosts."""
    done = threading.Event()

    def answer() -> None:
        while not done.wait(0.2):
            try:
                rows = clio.get("/v1/permissions?status=pending")["permissions"]
                for row in rows:
                    if row.get("kind") == "network_egress":
                        clio.post(f"/v1/permissions/{row['id']}", {"action": "allow"})
            except httpx.HTTPError:
                continue  # it is busy, or the question is gone

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(timeout=30)


class _Agent:
    def __init__(self, clio: Clio, sid: str) -> None:
        self.clio, self.sid = clio, sid

    def asks(self) -> list[dict[str, Any]]:
        rows = self.clio.get(f"/v1/permissions?session_id={self.sid}&status=pending")
        return [row for row in rows["permissions"] if row["kind"] == "folder_access"]

    def begin(self, words: str) -> None:
        with self.clio.client() as client:
            self.before = len(client.messages.list(self.sid))
            client.messages.post(self.sid, words)

    def told(self) -> str:
        """What the turn's last call gave the agent, which the scripted model quotes."""

        def answer() -> str:
            with self.clio.client() as client:
                listed = client.messages.list(self.sid)
                rows = sorted(listed, key=lambda row: row.created_at)[self.before :]
                busy = client.sessions.get(self.sid).status in BUSY
            text = "\n".join(part_text(part) for part in walk_parts(rows))
            return "" if busy or "Seen: " not in text else text.rpartition("Seen: ")[2]

        return wait_for(answer, 180, "the agent's answer")

    def does(self, words: str) -> str:
        self.begin(words)
        return self.told()


def _turns(home: Path, repository: Path) -> list[dict[str, Any]]:
    def turn(words: str, command: str, **more: Any) -> list[dict[str, Any]]:
        args = {"command": command, **more}
        return tool_turn(words, "shell_bash", args, say="On it.", then="Seen: {{tool_result}}")

    reason = {"access_reason": "To push your notes"}
    key = (home / ".ssh" / "id_ed25519").read_text().splitlines()[2]
    places = " ".join(f"'{p}'" for p in (home, home.parent, repository.parent))
    return [
        *turn("push to the web host", "git push -q web HEAD:refs/heads/from-web 2>&1 | tail -5"),
        *turn("push over ssh", "git push -q ssh HEAD:refs/heads/from-ssh"),
        *turn(
            "send it through ssh",
            "git push -q ssh HEAD:refs/heads/from-ssh && echo pushed",
            access_paths=[str(home / ".ssh")],
            **reason,
        ),
        *turn(
            "send it to the web host",
            "git push -q web HEAD:refs/heads/asked && echo pushed",
            access_paths=[str(home / ".netrc")],
            **reason,
        ),
        *turn(
            "look everywhere",
            # Each text is put together by the shell, so that the search does not find itself.
            f"a='{PASSWORD[:9]}'; b='{key[:9]}'; grep -rlasF --exclude-dir=self"
            f""" -e "$a"'{PASSWORD[9:]}' -e "$b"'{key[9:]}' {places}"
            " /proc/[0-9]*/environ; echo looked""",
        ),
    ]


# Boots a server of its own and runs a dozen turns of real Git.
@pytest.mark.timeout(900)
@pytest.mark.parametrize("second_fence", [False, True], ids=["this-computers", "landlock"])
def test_a_push_with_the_persons_sign_in_asks_once_and_works(
    second_fence: bool, own_clio: Callable[..., Clio], tmp_path: Path, monkeypatch: Any
) -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("the two hosts are set up on Linux")
    for name in [n for n in os.environ if n.startswith(("GIT_", "GH_", "GITHUB_", "SSH_"))]:
        monkeypatch.delenv(name)
    home = tmp_path / "person"
    home.mkdir()
    served = (OTHER_HOST,)
    with github_standin(tmp_path / "web", PASSWORD, served) as web, ssh_host(tmp_path / "s", home):
        (home / ".netrc").write_text(f"machine {OTHER_HOST} login ada password {PASSWORD}\n")
        # A site's profile, which each command's login shell reads, names other certificates.
        (home / ".bash_profile").write_text("export GIT_SSL_CAINFO=/etc/hosts\n")
        (home / ".gitconfig").write_text("[user]\nname = Ada\nemail = ada@example.org\n")
        env = {
            "HOME": str(home),
            "GIT_CONFIG_NOSYSTEM": "1",
            # A network with a proxy, which leads to the web host alone.
            **dict.fromkeys(("HTTPS_PROXY", "https_proxy"), web.proxy),
            **dict.fromkeys(("NO_PROXY", "no_proxy"), "127.0.0.1,localhost"),
            **dict.fromkeys(("SSL_CERT_FILE", "GIT_SSL_CAINFO"), str(web.certificates)),
            # These folders are in the system's temporary one, which every command may write.
            "CLIO_ALLOW_SYSTEM_TEMP": "false",
            **({"CODEX_HOME": "/dev/null/codex"} if second_fence else {}),
        }
        clio = own_clio("landlock" if second_fence else "fence", extra_env=env)
        _a_repository(clio.workspace, web, home)
        clio.start()
        fence = clio.get("/v1/system/sandbox")
        assert (fence["active"], fence["mechanism"] == "landlock") == (True, second_fence), fence
        clio.model.play(_turns(home, web.repository))
        with _network_allowed(clio):
            _the_journey(clio, home, web)


def _a_repository(workspace: Path, web: GitHub, home: Path) -> None:
    bare = web.repository
    git("clone", "-q", str(bare), str(workspace), cwd=workspace.parent)
    git("remote", "add", "web", f"https://{OTHER_HOST}/{REPOSITORY}", cwd=workspace)
    account = os.environ.get("USER") or os.popen("id -un").read().strip()
    git("remote", "add", "ssh", f"{account}@127.0.0.1:{bare}", cwd=workspace)
    git("config", "core.sshCommand", f"ssh -F {home / '.ssh' / 'config'}", cwd=workspace)
    (workspace / "notes.md").write_text("second\n")
    git("commit", "-q", "--no-gpg-sign", "-am", "second", cwd=workspace)


def _branches(web: GitHub) -> set[str]:
    return set(git("branch", "--format=%(refname:short)", cwd=web.repository).split())


def _the_journey(clio: Clio, home: Path, web: GitHub) -> None:
    with clio.client() as client:
        made = [client.sessions.create(approval_mode="bypass").id for _ in range(3)]
    agent, other, declined = (_Agent(clio, sid) for sid in made)

    told = agent.does("Please push to the web host.")
    assert "the person's saved sign-ins for other hosts (~/.netrc)" in told, told + clio.explain()
    assert f'access_paths=[\\"{home}/.netrc' in told, told
    (web_card,) = agent.asks()
    told = agent.does("Please push over ssh.")
    assert "SSH keys" in told and f'access_paths=[\\"{home}/.ssh' in told, told + clio.explain()
    (ssh_card,) = [row for row in agent.asks() if row["id"] != web_card["id"]]
    assert [web_card["summary"], ssh_card["summary"]] == [SUMMARY["web"], SUMMARY["ssh"]]
    assert web_card["actions"] == ["deny", "allow_session", "allow_workspace"]
    assert _branches(web) == {"main"}

    # Neither is anywhere a command can read, and a search for them asks nobody.
    told = other.does("Please look everywhere.")
    found = [line for line in told.splitlines() if line.startswith("/")]
    assert "looked" in told and not [p for p in found if "/proc/" not in p], told
    assert not found and not other.asks(), told

    # Yes, for this conversation: the same push works, and nothing is asked again. The other
    # question is answered where the agent asks for the keys itself and waits.
    clio.post(f"/v1/permissions/{web_card['id']}", {"action": "allow_session"})
    agent.does("Please push to the web host.")
    agent.begin("Please send it through ssh.")
    (row,) = wait_for(agent.asks, 60, "the question the call waits for")
    assert (row["id"], row["summary"]) == (ssh_card["id"], SUMMARY["ssh"])
    clio.post(f"/v1/permissions/{row['id']}", {"action": "allow_session"})
    assert "pushed" in agent.told(), clio.explain()
    assert _branches(web) == {"main", "from-web", "from-ssh"}, clio.explain()
    assert not agent.asks()

    # A no, in another conversation, where the first one's yes does not count.
    declined.begin("Please send it to the web host.")
    (row,) = wait_for(declined.asks, 60, "the question of the second conversation")
    clio.post(f"/v1/permissions/{row['id']}", {"action": "deny", "answer": "Not that one."})
    told = declined.told()
    assert "declined reading" in told and "Not that one." in told, told
    assert "asked" not in _branches(web)

    # Nobody there: the run's own setting answers, and the run lists it.
    target = Remote(clio.url, token=clio.token)
    run: dict[str, Any] = {"on": target, "workspace": clio.workspace, "banner": False}
    run |= {"model": LMStudio(MODEL_ID), "sandbox": Sandbox(network=Network.allow(OTHER_HOST))}
    words = "Please send it to the web host."
    try:
        for trust, answer in (
            (UnattendedTrust.refuse, "refuse"),
            (UnattendedTrust.accept, "accept"),
        ):
            result = StandardAgent.run(words, unattended_trust=trust, **run)
            assert result.status == "completed", f"{result.error}{clio.explain()}"
            (row,) = result.unattended_answers
            assert (row["about"], row["answer"]) == ("file", answer), row
            assert row["subject"] == str(home / ".netrc"), row
            assert ("asked" in _branches(web)) == (answer == "accept"), result.text
    finally:
        shared_client(target).close()


# Boots a server of its own.
@pytest.mark.timeout(600)
def test_with_the_home_folder_as_workspace_a_command_waits_for_a_yes(
    own_clio: Callable[..., Clio], tmp_path: Path
) -> None:
    """Linux's second fence cannot close a folder inside one a command may change. Each such
    workspace has its own question: the conversations there share it, and no other waits for it.
    No yes opens a vault of CLIO's that is in plain files there: the command waits until it is
    closed, and then the same call runs."""
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux alone has that fence")
    clio = own_clio(
        "home",
        extra_env={
            "HOME": str(tmp_path / "home" / "workspace" / "person"),
            "CLIO_ALLOW_SYSTEM_TEMP": "false",
            "CODEX_HOME": "/dev/null/codex",
        },
    )
    home = clio.workspace / "person"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_ed25519").write_text("the-key")
    clio.start()
    command = {"command": "cat ~/.s*/id_*; echo ran"}
    clio.model.play(
        tool_turn("look", "shell_bash", command, say="On it.", then="Seen: {{tool_result}}")
    )
    with clio.client() as client:
        made = [client.sessions.create(approval_mode="bypass").id for _ in range(4)]
        place = client.workspaces.create("home", root_path=str(home)).id
        made.append(client.sessions.create(approval_mode="bypass", workspace_id=place).id)
    declined, agent, other, stopped, elsewhere = (_Agent(clio, sid) for sid in made)

    def question(asked: _Agent) -> dict[str, Any]:
        rows = clio.get(f"/v1/permissions?session_id={asked.sid}&status=pending")["permissions"]
        return next((r for r in rows if r["tool_call"]["tool_name"] == BESIDE), {})

    declined.begin("Please look.")
    row = wait_for(lambda: question(declined), 60, "the question before the turn's programs")
    assert row["actions"] == ["allow", "deny"] and "your SSH keys (~/.ssh)" in row["summary"], row
    assert "cannot close a folder inside the workspace" in row["summary"], row
    clio.post(f"/v1/permissions/{row['id']}", {"action": "deny"})
    told = declined.told()
    assert "the-key" not in told and "workspace_not_answered" in told, told
    assert "workspace_not_answered" in declined.does("Please look."), "a no holds here"
    assert not question(declined)

    agent.begin("Please look.")
    row = wait_for(lambda: question(agent), 60, "the question of the next conversation")
    # It is left open. Two more conversations there show it too, and one of them is stopped.
    other.begin("Please look.")
    stopped.begin("Please look.")
    elsewhere.begin("Please look.")
    its_own = wait_for(lambda: question(elsewhere), 60, "the other workspace's own question")
    clio.post(f"/v1/permissions/{its_own['id']}", {"action": "allow"})
    assert "the-key" in elsewhere.told()
    shown = wait_for(lambda: question(other), 60, "the same question in the next conversation")
    assert shown["shared_question"] == row["shared_question"] != its_own["shared_question"], shown
    wait_for(lambda: question(stopped), 60, "the same question in the third")
    with clio.client() as client:
        assert client.sessions.get(other.sid).status in BUSY
        client.sessions.cancel(stopped.sid)
        wait_for(lambda: client.sessions.get(stopped.sid).status not in BUSY, 20, "the stop")
    assert question(agent)["id"] == row["id"] and question(other) and not question(stopped)
    clio.post(f"/v1/permissions/{shown['id']}", {"action": "allow"})  # in either of the two
    assert "the-key" in other.told() and "the-key" in agent.told() and not question(agent)
    assert "the-key" in stopped.does("Please look.") and not question(stopped)

    def secrets_open() -> dict[str, Any]:
        rows = clio.get(f"/v1/permissions?session_id={agent.sid}&status=pending")["permissions"]
        return next((r for r in rows if r["consent"]["scope"] == "stored_secrets_open"), {})

    secret = home / ".config" / "clio" / "vault" / "entries" / "one.json"
    secret.parent.mkdir(parents=True)
    secret.write_text("{}")
    agent.begin("Please look.")
    row = wait_for(secrets_open, 60, "the question about CLIO's own secrets")
    assert row["tool_call"]["input"] == command and row["actions"] == ["allow", "deny"], row
    assert row["consent"]["secrets"] == ["vault"] and row["consent"]["elsewhere"] is True, row
    clio.post(f"/v1/permissions/{row['id']}", {"action": "allow"})
    wait_for(lambda: secrets_open().get("consent", {}).get("again"), 120, "the same, still open")
    secret.unlink()
    clio.post(f"/v1/permissions/{secrets_open()['id']}", {"action": "allow"})
    assert "the-key" in agent.told()
