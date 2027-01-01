"""Journey: the agent runs a long remote command over ssh from inside the OS fence.

Relay and Compute send whole scripts to a cluster as one ssh argument. Inside the fence,
ssh goes through CLIO's ssh shim; on Windows a ``.cmd`` shim put every call through
cmd.exe and its 8191-character limit, so a long command failed with "The command line is
too long." before ssh started (0.9.7.3 failure #2).

Linux: CI provides a real sshd on 127.0.0.1 with a key and known_hosts entry; the remote
side counts the 12,000-character argument it received (over cmd.exe's 8,191 and under
the shell tool's own 16,000-character command limit). Windows runners have no sshd, so
the journey connects to a closed port and checks that ssh itself ran and reported the
connection, not the shell's argument limit.

A loopback host needs the person's consent, and so do their SSH keys, so this attended journey
answers CLIO's "Connect to 127.0.0.1" and "Allow reading your SSH keys" cards through the
public API, as the person would.

CI sets ``CLIO_E2E_SSH=1`` once the host is prepared; without it the journey is skipped
outside CI and fails in CI.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import Clio, tool_turn, wait_for

pytestmark = pytest.mark.e2e

LENGTH = 12_000


def _require_ssh() -> None:
    if os.environ.get("CLIO_E2E_SSH") == "1":
        return
    if os.environ.get("CI"):
        pytest.fail("CI must prepare ssh for this journey and set CLIO_E2E_SSH=1")
    pytest.skip("needs a host prepared for ssh (CLIO_E2E_SSH=1)")


def _ssh_command() -> str:
    remote = f"printf %s {'x' * LENGTH} | wc -c"
    options = "-o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10"
    if os.name == "nt":
        return f"ssh {options} -p 1 127.0.0.1 '{remote}' 2>&1"
    return f"ssh {options} 127.0.0.1 '{remote}' 2>&1"


class _Person:
    """Answers CLIO's two cards, for the keys and the host, as the person does in the app.

    An unattended run would refuse this connection. In an attended session the
    card appears while ssh waits on CLIO's proxy; ssh's own ConnectTimeout keeps running.
    """

    def __init__(self, clio: Clio) -> None:
        self._clio = clio
        self._stop = threading.Event()
        self.answered: list[dict] = []
        self.keys: list[list[str]] = []
        self._thread = threading.Thread(target=self._watch, name="e2e-person", daemon=True)

    def __enter__(self) -> "_Person":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def _watch(self) -> None:
        while not self._stop.wait(0.2):
            try:
                rows = self._clio.get("/v1/permissions?status=pending")["permissions"]
            except Exception:  # noqa: BLE001 — the server is busy; look again
                continue
            for row in rows:
                if row.get("kind") == "folder_access":
                    self._clio.post(f"/v1/permissions/{row['id']}", {"action": "allow_session"})
                    self.keys.append(row["access"]["folders"])
                    continue
                target = (row.get("tool_call") or {}).get("input") or {}
                if row.get("kind") != "network_egress" or target.get("host") != "127.0.0.1":
                    continue
                self._clio.post(f"/v1/permissions/{row['id']}", {"action": "allow"})
                self.answered.append(row)


# The loopback consent must start with no earlier grants or unattended shell calls.
@pytest.mark.timeout(600)
def test_long_ssh_argument_reaches_ssh(own_clio: Callable[..., Clio]) -> None:
    _require_ssh()
    clio = own_clio()
    clio.start()
    keys = str((Path.home() / ".ssh").resolve())
    asked = {} if os.name == "nt" else {"access_paths": [keys], "access_reason": "To sign in"}
    clio.model.play(
        tool_turn(
            "count the characters remotely",
            "shell_bash",
            {"command": _ssh_command(), **asked},
            say="Running it over ssh.",
            then="ssh output: {{tool_result}}",
        )
    )
    with _Person(clio) as person, clio.client() as client:
        sid = client.sessions.create(approval_mode="bypass").id
        client.messages.post(sid, "Please count the characters remotely.")
        result = wait_for(
            lambda: next(
                (
                    m
                    for m in client.messages.list(sid)
                    if m.role == "assistant" and (m.stop_reason == "end_turn" or m.error_info)
                ),
                None,
            ),
            180,
            "the remote count",
        )
    assert not result.error_info, f"{result.error_info}{clio.explain()}"
    output = result.text()
    if os.name != "nt":
        assert [row.get("title") for row in person.answered] == [
            "Connect to 127.0.0.1 on port 22"
        ], (
            f"the person was not asked once about the loopback host: {person.answered}\n"
            f"{output}{clio.explain()}"
        )
        assert person.keys == [[keys]], f"the keys were not asked about once: {person.keys}"
    assert "too long" not in output.lower(), f"the shell's argument limit stopped ssh: {output}"
    if os.name == "nt":
        assert "127.0.0.1" in output or "port 1" in output, (
            f"ssh did not report the connection it attempted: {output}{clio.explain()}"
        )
    else:
        assert str(LENGTH) in output, f"the remote side did not get the argument: {output}"
