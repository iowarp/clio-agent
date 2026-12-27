"""``Remote(Ssh(...))`` without a machine: the target's rules and the ``ssh`` it runs.

``ssh`` is a stand-in on ``PATH`` that records its arguments and runs the command on this
machine, or refuses as OpenSSH does. The journey over a real ``sshd`` is
``e2e/test_remote_ssh.py``.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from clio_agent.client.deploy import Remote, connect
from clio_agent.client.ssh import Ssh, SshRunner, SshUnavailable
from clio_agent.gact.infrastructure.models import CommandSpec

posix = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None, reason="the stand-in is a script"
)


@pytest.mark.parametrize(
    ("target", "kwargs", "message"),
    [
        ("https://clio.example.org", {"keep": True}, r"for Remote\(Ssh"),
        ("https://clio.example.org", {"port": 17811}, r"for Remote\(Ssh"),
        (Ssh("polaris"), {"port": 0}, "between 1 and 65535"),
        (Ssh("polaris"), {"install_root": "clio"}, "from / or ~/"),
        (Ssh("polaris"), {"install_root": "~"}, "folder of its own"),
    ],
)
def test_a_remote_that_contradicts_itself_fails_where_it_is_written(
    target: str | Ssh, kwargs: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        Remote(target, **kwargs)


def test_a_host_cannot_be_an_ssh_option() -> None:
    with pytest.raises(ValueError, match="host="):
        Ssh("-oProxyCommand=touch /tmp/x")


def _stand_in(folder: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> Path:
    script = folder / "ssh"
    script.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" >> {folder}/argv\n{body}\n')
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return folder / "argv"


@posix
def test_a_step_runs_over_the_persons_ssh_and_shows_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = _stand_in(tmp_path, monkeypatch, 'exec sh -c "${@: -1}"')
    ssh = Ssh("node7", user="jane", port=2222, jump="gate.example.org")
    script = 'printf "%s|%s|" "$1" "$KEY"; cat'
    spec = CommandSpec(program="bash", args=["-c", script, "x", "it's $HOME\n2"], stdin="input")
    done = SshRunner(ssh).run(spec, {"KEY": "sk-hidden\nline two"})
    assert done.stdout == "it's $HOME\n2|sk-hidden\nline two|input"
    given = argv.read_text(encoding="utf-8")
    assert "BatchMode=yes" in given and "sk-hidden" not in given
    assert "-l\njane\n-p\n2222\n-J\ngate.example.org\n--\nnode7\n" in given


@posix
@pytest.mark.parametrize(
    ("said", "reason"),
    [
        ("jane@node7: Permission denied (publickey,keyboard-interactive).", "ssh_sign_in_needed"),
        ("Host key verification failed.", "ssh_host_key_unknown"),
        ("ssh: connect to host node7 port 22: Connection refused", "ssh_connection_failed"),
    ],
)
def test_a_machine_ssh_cannot_reach_alone_is_a_typed_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, said: str, reason: str
) -> None:
    _stand_in(tmp_path, monkeypatch, f"echo '{said}' >&2; exit 255")
    with pytest.raises(SshUnavailable) as raised:
        connect(Remote(Ssh("node7")), banner=False)
    assert raised.value.reason == reason
    assert "`ssh node7`" in str(raised.value)
