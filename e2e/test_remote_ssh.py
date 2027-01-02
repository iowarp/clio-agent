"""Journey: a script runs its agent on a machine it reaches over SSH.

The machine is this one, behind a real ``sshd`` on a loopback port with its own host key,
account key and home. ``examples/sdk/remote_ssh.py`` finds no CLIO there, installs one,
starts it, runs a turn through the forwarded port, and stops it at the end; a second script
connects to it meanwhile and does not stop it.

Installing is the one step not exercised: PyPI does not have the checkout under test, so
``ssh.release_install`` is replaced with :func:`checkout_install`.
"""

from __future__ import annotations

import os
import re
import runpy
import shutil
import socket
import subprocess
import sys
import sysconfig
from collections.abc import Iterator
from pathlib import Path

import psutil
import pytest
from conftest import (
    MODEL_ID,
    REPO,
    Model,
    _free_core_port_block,
    _free_port,
    failed_journeys,
    tool_turn,
    wait_for,
)

from clio.deploy import Remote, Ssh, connect, shared_client
from clio_agent.client import ssh as ssh_target
from clio_agent.gact.infrastructure.models import CommandSpec

SSHD = shutil.which("sshd", path=f"{os.environ.get('PATH', '')}:/usr/sbin:/usr/local/sbin")

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        sys.platform != "linux" or SSHD is None or shutil.which("ssh") is None,
        reason="needs Linux with OpenSSH's sshd and ssh installed",
    ),
]

CHECKOUT_INSTALL = r"""
set -e
root="$1"; repo="$2"; python="$3"
mkdir -p "$root/bin" "$root/clio-agent"
"$python" -m venv --without-pip "$root/clio-agent/.venv"
printf '%s\nimport site; site.addsitedir("%s")\n' "$repo/src" "$4" > "$(echo "$root"/clio-agent/.venv/lib/python3*/site-packages)/checkout.pth"
entry="$root/clio-agent/.venv/bin/clio-agent"
printf '#!%s\nimport sys\nfrom clio_agent.ui.cli import main\nsys.exit(main())\n' \
  "$root/clio-agent/.venv/bin/python" > "$entry"
cp "$repo/install/clio" "$root/bin/clio"
chmod +x "$entry" "$root/bin/clio"
"""


def checkout_install(root: str, version: str) -> CommandSpec:
    """FOR THIS JOURNEY ONLY: lay the checkout under test into ``root``, as the installer
    lays a release there."""

    packages = sysconfig.get_path("purelib")
    return CommandSpec(
        program="bash",
        args=["-c", CHECKOUT_INSTALL, "clio", root, str(REPO), sys.executable, packages],
        timeout_seconds=120,
    )


class Machine:
    """This computer, as a machine named ``polaris`` in a private ssh config."""

    def __init__(self, folder: Path, model: Model) -> None:
        self.home = folder / "home"
        self.runs = folder / "runs"
        self.config = folder / "ssh_config"
        self.state = folder / "runtime"
        self.port = _free_port()
        for made in (self.home, self.runs, self.state):
            made.mkdir()
        self._write(folder, model)
        self._sshd = subprocess.Popen(  # noqa: S603 - fixed argv
            [str(SSHD), "-D", "-e", "-f", str(folder / "sshd_config")],
            stderr=(folder / "sshd.log").open("wb"),
        )
        wait_for(lambda: listening(self.ssh_port), 20, "sshd to listen", step=0.1)

    def _write(self, folder: Path, model: Model) -> None:
        for name in ("host_key", "user_key", "other_key"):
            subprocess.run(  # noqa: S603
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(folder / name)],  # noqa: S607
                check=True,
            )
        shutil.copy(folder / "user_key.pub", folder / "authorized_keys")
        self.ssh_port = _free_port()
        (folder / "sshd_config").write_text(
            f"Port {self.ssh_port}\nListenAddress 127.0.0.1\nHostKey {folder}/host_key\n"
            f"PidFile {folder}/sshd.pid\nAuthorizedKeysFile {folder}/authorized_keys\n"
            "StrictModes no\nUsePAM no\nPasswordAuthentication no\n"
            "KbdInteractiveAuthentication no\nPermitRootLogin yes\n"
            f"SetEnv HOME={self.home}\n",
            encoding="utf-8",
        )
        host_key = (folder / "host_key.pub").read_text(encoding="utf-8")
        known = f"[127.0.0.1]:{self.ssh_port} {host_key}"
        (folder / "known_hosts").write_text(known, encoding="utf-8")
        shared = (
            f"  HostName 127.0.0.1\n  Port {self.ssh_port}\n  IdentitiesOnly yes\n"
            f"  UserKnownHostsFile {folder}/known_hosts\n  IdentityAgent none\n"
        )
        self.config.write_text(
            f"Host polaris\n{shared}  IdentityFile {folder}/user_key\n"
            f"Host locked\n{shared}  IdentityFile {folder}/other_key\n",
            encoding="utf-8",
        )
        network = {
            name: value
            for name, value in os.environ.items()
            if name.lower().endswith("_proxy") or name.endswith(("CA_BUNDLE", "CERT_FILE"))
        }
        account = {
            **network,
            "CLIO_RUNTIME_STATE_DIR": str(self.state),
            "CLIO_CORE_PORT": str(_free_core_port_block()),
            "CLIO_ARC_CTE_FILE_CAPACITY": "256MB",
            "CLIO_DEFAULT_WORKSPACE": str(self.runs),
            "CLIO_LM_PROVIDER": "lm_studio",
            "CLIO_LM_API_BASE": model.base_url,
            "CLIO_LM_MODEL": MODEL_ID,
            # The example's agent carries the browser and the document tools. Their downloads
            # are off here as in every journey (conftest.py): this account inherits nothing.
            "CLIO_BROWSER_PREPARE_AT_START": "0",
            "CLIO_SKIP_BACKGROUND_PACKAGE_PREP": "1",
        }
        lines = [f"export {name}='{value}'" for name, value in account.items()]
        (self.home / ".profile").write_text("\n".join([*lines, ""]), encoding="utf-8")

    @property
    def root(self) -> Path:
        return self.home / ".clio"

    def server(self) -> psutil.Process | None:
        """The CLIO server installed in this machine's account, while it runs."""

        binary = str(self.root / "clio-agent" / ".venv" / "bin" / "clio-agent")
        for process in psutil.process_iter(["cmdline"]):
            if binary in (process.info["cmdline"] or []):
                return process
        return None

    def log(self) -> str:
        texts = (path.read_text(errors="replace") for path in self.root.rglob("clio-server.*.log"))
        return "\n--- remote server log ---\n" + "\n".join(texts)[-6000:]

    def close(self) -> None:
        """End sshd and whatever still runs with this machine's home."""

        self._sshd.terminate()
        self._sshd.wait(timeout=20)
        left = []
        for process in psutil.process_iter():
            try:
                if process.environ().get("CLIO_RUNTIME_STATE_DIR") == str(self.state):
                    process.kill()
                    left.append(process)
            except (psutil.Error, OSError):
                continue
        psutil.wait_procs(left, timeout=20)


def ended(process: psutil.Process) -> bool:
    """Whether ``process`` has exited, also while nobody has collected its exit status: over
    SSH that is the machine's init, in its own time."""

    try:
        return not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def listening(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


@pytest.fixture(scope="module")
def machine(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Machine]:
    if os.getuid() == 0:
        Path("/run/sshd").mkdir(exist_ok=True)  # a root sshd's privilege separation folder
    folder, before = tmp_path_factory.mktemp("ssh"), failed_journeys()
    served = Machine(folder, model)
    try:
        yield served
    finally:
        served.close()
        if failed_journeys() == before:
            shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture(autouse=True)
def reached(machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``ssh`` with the journey's config, and the checkout as what gets installed."""

    wrapper = tmp_path / "bin" / "ssh"
    wrapper.parent.mkdir()
    wrapper.write_text(f'#!/bin/sh\nexec {shutil.which("ssh")} -F {machine.config} "$@"\n')
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{wrapper.parent}:{os.environ['PATH']}")
    monkeypatch.setattr(ssh_target, "release_install", checkout_install)


def test_a_port_held_by_another_program_fails_the_claim(machine: Machine) -> None:
    with socket.socket() as other:
        other.bind(("127.0.0.1", machine.port))
        other.listen()
        with pytest.raises(ssh_target.ServerClaimFailed) as raised:
            connect(Remote(Ssh("polaris"), port=machine.port), banner=False)
    message = str(raised.value)
    assert f"port {machine.port} on polaris" in message and f"pid {os.getpid()}" in message
    assert not machine.root.exists()  # nothing was installed


def test_a_machine_that_wants_a_person_says_what_to_set_up(machine: Machine) -> None:
    with pytest.raises(ssh_target.SshUnavailable) as raised:
        connect(Remote(Ssh("locked"), port=machine.port), banner=False)
    assert raised.value.reason == "ssh_sign_in_needed"
    assert "ssh-copy-id" in str(raised.value) and "`ssh locked`" in str(raised.value)


# Boots a server on a fresh home before the run.
@pytest.mark.timeout(600)
def test_the_example_installs_starts_runs_and_stops_a_remote_clio(
    machine: Machine, model: Model, capfd: pytest.CaptureFixture[str]
) -> None:
    example = REPO / "examples" / "sdk" / "remote_ssh.py"
    page = REPO / "site/src/content/docs/docs/python/remote-ssh.mdx"
    shown = re.findall(r"```python\n(.*?)```", page.read_text(encoding="utf-8"), re.DOTALL)
    source = example.read_text(encoding="utf-8")
    assert shown and all(block in source for block in shown), "the page shows other code"

    folder = machine.runs / "run12"
    folder.mkdir()
    (folder / "run.log").write_text("step 400 of 400\nosprey: finished\n", encoding="utf-8")
    model.play(
        tool_turn(
            "did it finish",
            "read_file",
            {"path": "run.log"},
            say="Reading the log.",
            then="It finished: {{tool_result}}",
        )
    )
    arguments = [
        "polaris",
        str(folder),
        f"--port={machine.port}",
        f"--model=lm_studio/{MODEL_ID}",
    ]
    # Absent: it installs, starts, forwards and runs.
    assert runpy.run_path(str(example))["main"](arguments) == 0, machine.log()
    target = Remote(Ssh("polaris"), port=machine.port)
    first = shared_client(target)  # the client the example's run opened
    try:
        out, err = capfd.readouterr()
        assert "osprey: finished" in out, f"{out}{model.journal()}"
        assert "installing CLIO" in err
        assert f"started a CLIO server on polaris, port {machine.port} (this script owns" in err
        server = machine.server()
        assert server is not None and first.connection is not None and first.connection.started
        token = server.environ()["CLIO_GACT_BEARER_TOKEN"]
        assert token not in out + err
        assert not [p for p in psutil.process_iter(["cmdline"]) if token in str(p.info["cmdline"])]

        # Present: another script connects, and does not stop it.
        with connect(target) as second:
            assert second.connection is not None and not second.connection.started
            assert second.workspaces.list() and not second.options.is_local
            forwarded = second.connection.port
        assert f"attached to the CLIO server on polaris, port {machine.port}" in (
            capfd.readouterr().err
        )
        assert not listening(forwarded)
        assert first.health().overall_status and server.is_running()
        forwarded = first.connection.port
    finally:
        first.close()
    # Closing returns once the server it started there has stopped, as it does on this computer.
    assert ended(server) and not listening(machine.port), machine.log()
    assert "required a hard kill" not in machine.log()  # clio-core wrote out what it held
    assert not listening(forwarded)
