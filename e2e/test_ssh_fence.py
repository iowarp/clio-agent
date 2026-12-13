"""Journey: the agent runs a long remote command over ssh from inside the OS fence.

Relay and Compute send whole scripts to a cluster as one ssh argument. Inside the fence,
ssh goes through CLIO's ssh shim; on Windows a ``.cmd`` shim put every call through
cmd.exe and its 8191-character limit, so a long command failed with "The command line is
too long." before ssh started (0.9.7.3 failure #2).

Linux: CI provides a real sshd on 127.0.0.1 with a key and known_hosts entry; the remote
side counts the 20,000-character argument it received. Windows runners have no sshd, so
the journey connects to a closed port and checks that ssh itself ran and reported the
connection, not the shell's argument limit.

CI sets ``CLIO_E2E_SSH=1`` once the host is prepared; without it the journey is skipped
outside CI and fails in CI.
"""

from __future__ import annotations

import os

import pytest
from conftest import Clio

pytestmark = pytest.mark.e2e

LENGTH = 20_000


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


# Boots the shared server on first use; ssh runs as a fenced child through the shim.
@pytest.mark.timeout(600)
def test_long_ssh_argument_reaches_ssh(clio: Clio) -> None:
    _require_ssh()
    clio.model.play(
        [
            {
                "when": {"user": "count the characters remotely", "step": 0},
                "reply": {
                    "text": "Running it over ssh.",
                    "calls": [{"name": "shell_bash", "arguments": {"command": _ssh_command()}}],
                },
            },
            {
                "when": {"after_tool": "shell_bash"},
                "reply": {"text": "ssh output: {{tool_result}}"},
            },
        ]
    )
    with clio.client() as client:
        result = client.run("Please count the characters remotely.")
    assert result.status == "completed", f"{result.status}: {result.error}{clio.explain()}"
    output = result.text
    assert "too long" not in output.lower(), f"the shell's argument limit stopped ssh: {output}"
    if os.name == "nt":
        assert "127.0.0.1" in output or "port 1" in output, (
            f"ssh did not report the connection it attempted: {output}{clio.explain()}"
        )
    else:
        assert str(LENGTH) in output, f"the remote side did not get the argument: {output}"
