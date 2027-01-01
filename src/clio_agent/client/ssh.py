"""``Remote(Ssh(...))``: find a CLIO on another machine over SSH, or start one there.

It runs the person's own OpenSSH (``ssh``), so their ``~/.ssh/config``, keys, agent, jump
hosts and shared connections apply. ``BatchMode=yes`` is always set: a script never waits
for a password or a code (:class:`SshUnavailable` says what to do once by hand).

:class:`SshLauncher` runs the steps the server uses to deploy a remote CLIO, from the same
command text (:mod:`clio_agent.gact.infrastructure.clio_agent_deploy` and
``remote_lifecycle``):

1. **Claim** the port on the remote loopback. A CLIO of this version is connected to and
   never stopped; anything else raises :class:`ServerClaimFailed`.
2. **Install** exactly this CLIO version from PyPI under the install root, unless it is
   there already. A development build cannot be deployed: PyPI does not have it.
3. **Start** it on the remote loopback with a bearer token made for this launch.
4. **Forward** a local port to it. The forward's remote end is a process that ends when
   the connection does, and the client is registered as that process: a server this script
   started stops itself when the script dies or the connection is lost.
5. **Stop** what was started, unless ``keep``, and end the forward.

Commands reach the remote machine base64-encoded, so its login shell may be any. What the
server gets in its environment (the token, a provider's key) goes over standard input and
never appears on a command line.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import IO, TYPE_CHECKING, Any, Literal

from clio_agent.client.connection import (
    ServerSetupError,
    ServerStartFailed,
    ServerUnavailable,
    start_failed,
)
from clio_agent.client.launcher import Address, Found

if TYPE_CHECKING:
    from clio_agent.gact.infrastructure.models import CommandSpec
    from clio_agent.gact.infrastructure.remote_lifecycle import RemoteLaunch

logger = logging.getLogger("clio_agent.client")

#: Seconds ssh may take to reach a host, jump hosts included.
CONNECT_TIMEOUT_S = 30
#: Seconds added to a step's own limit for connecting and signing in.
STEP_MARGIN_S = 60.0
#: Seconds the forward may take to come up.
FORWARD_TIMEOUT_S = 90.0
#: Seconds the forward's ssh gets to end by itself.
FORWARD_END_S = 5.0
#: ssh's own exit code for a connection it could not make.
_SSH_FAILED = 255

SshReason = Literal[
    "ssh_not_installed", "ssh_sign_in_needed", "ssh_host_key_unknown", "ssh_connection_failed"
]


class SshUnavailable(ServerUnavailable):
    """The machine cannot be reached over SSH without a person.

    Attributes:
        reason: ``ssh_not_installed``, ``ssh_sign_in_needed`` (it wants a password, a code
            or another key), ``ssh_host_key_unknown`` or ``ssh_connection_failed``.
    """

    def __init__(self, reason: SshReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class ServerClaimFailed(ServerSetupError):
    """The remote port is held by something other than a CLIO of this version."""


@dataclass(frozen=True)
class Ssh:
    """A machine reached with the person's own OpenSSH.

    Attributes:
        host: A ``Host`` of ``~/.ssh/config``, or a host name.
        user: The account there. Default: what ``~/.ssh/config`` says.
        port: The machine's SSH port. Default: what ``~/.ssh/config`` says.
        jump: A host to go through, as ``ssh -J`` takes it: ``"user@gateway:22"``.
    """

    host: str
    user: str | None = None
    port: int | None = None
    jump: str | None = None

    def __post_init__(self) -> None:
        for name in ("host", "user", "jump"):
            value = getattr(self, name)
            if value is None and name != "host":
                continue
            if not isinstance(value, str) or not re.fullmatch(r"[^\s-]\S*", value):
                raise ValueError(f"Ssh({name}=...) must be a name without spaces; got {value!r}")
        if self.port is not None and not 1 <= self.port <= 65535:
            raise ValueError(f"Ssh(port=...) must be between 1 and 65535; got {self.port}")

    def arguments(self) -> list[str]:
        """The arguments that name this machine to ``ssh``."""

        named = [("-l", self.user), ("-p", self.port), ("-J", self.jump)]
        flags = [part for flag, value in named if value is not None for part in (flag, str(value))]
        return [*flags, "--", self.host]


# --------------------------------------------------------------------------- #
# running commands and holding a forward
# --------------------------------------------------------------------------- #

#: Reads ``NAME base64`` lines up to an empty one into the environment, then runs the rest.
_READ_ENV = (
    'while IFS=" " read -r clio_name clio_value; do [ -n "$clio_name" ] || break; '
    'export "$clio_name=$(printf %s "$clio_value" | base64 -d)"; done; unset clio_name clio_value\n'
)
_FORWARD_READY = "clio-forward-ready"


def _encoded(text: str) -> str:
    return base64.b64encode(text.encode()).decode("ascii")


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1].removeprefix("xx ") if lines else ""


def _apart() -> dict[str, Any]:
    """Popen arguments for a process Ctrl-C in this terminal must not end."""

    if os.name == "nt":
        return {
            "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        }
    return {"start_new_session": True}


class SshRunner:
    """Runs commands on one machine and forwards ports to it, with the person's ``ssh``."""

    def __init__(self, ssh: Ssh) -> None:
        self.ssh = ssh

    def _command(self, *options: str) -> list[str]:
        program = shutil.which("ssh")
        if program is None:
            raise SshUnavailable(
                "ssh_not_installed",
                f"Remote(Ssh({self.ssh.host!r})) needs the ssh command on this machine, and "
                "there is none on PATH. Install OpenSSH's client.",
            )
        fixed = ("BatchMode=yes", f"ConnectTimeout={CONNECT_TIMEOUT_S}", "RemoteCommand=none")
        given = [part for option in (*fixed, *options) for part in ("-o", option)]
        return [program, "-T", *given]

    def run(
        self, spec: CommandSpec, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run ``spec`` there and return its exit code and output.

        Args:
            spec: One of the server's deployment steps.
            env: Added to its environment, over standard input.

        Raises:
            SshUnavailable: ssh could not connect or sign in.
            subprocess.TimeoutExpired: It took longer than ``spec`` allows.
        """

        script = _READ_ENV + "exec " + shlex.join([spec.program, *spec.args])
        remote = f"bash -c 'eval \"$(printf %s {_encoded(script)} | base64 -d)\"'"
        rows = "".join(f"{name} {_encoded(value)}\n" for name, value in (env or {}).items())
        # The person's own LocalForward lines would collide with the ssh they may have open.
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [*self._command("ClearAllForwardings=yes"), *self.ssh.arguments(), remote],
            input=f"{rows}\n{spec.stdin}",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=spec.timeout_seconds + STEP_MARGIN_S,
            check=False,
        )
        if done.returncode == _SSH_FAILED:
            raise self.unavailable(done.stderr)
        return done

    def unavailable(self, stderr: str) -> SshUnavailable:
        """The error for an ``ssh`` that could not connect, from what it printed."""

        by_hand = shlex.join(["ssh", *(part for part in self.ssh.arguments() if part != "--")])
        said = _last_line(stderr) or "it gave no reason"
        host = self.ssh.host
        if "Host key verification failed" in stderr:
            return SshUnavailable(
                "ssh_host_key_unknown",
                f"ssh does not know {host}'s host key, or it changed, and a script does not "
                f"accept one for you. Run `{by_hand}` once, check the key, and run the "
                "script again.",
            )
        if "Permission denied" in stderr or "Too many authentication failures" in stderr:
            return SshUnavailable(
                "ssh_sign_in_needed",
                f"{host} did not let ssh in without asking ({said}). A script never answers "
                "for a password or a code. Set this up once by hand: a key that is accepted "
                "there (ssh-copy-id) and loaded in your agent (ssh-add). If it asks for a "
                "code on every connection, let ssh share one connection (ControlMaster auto, "
                "ControlPath and ControlPersist in ~/.ssh/config), "
                f"sign in with `{by_hand}` and run the script again.",
            )
        return SshUnavailable(
            "ssh_connection_failed",
            f"ssh could not connect to {host}: {said}. Check that `{by_hand}` works.",
        )

    def forward(self, remote_port: int) -> Forward:
        """Forward a free local port to ``remote_port`` on that machine's loopback."""

        from clio_agent.client.deploy import free_port  # noqa: PLC0415 - deploy imports this

        return Forward(self, free_port(), remote_port)


class Forward:
    """A local port forwarded to a remote one, for as long as this process holds it.

    ``ssh`` runs a remote ``cat`` that reads this process's pipe, so both ends go when
    this process does, however it ends.

    Attributes:
        local_port: The port on this machine's loopback.
        remote_pid: The remote process that lives as long as the forward.
    """

    def __init__(self, runner: SshRunner, local_port: int, remote_port: int) -> None:
        self._runner = runner
        self.local_port = local_port
        self.remote_pid = 0
        self._spec = f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}"
        self._ready = threading.Event()
        self._stderr: IO[bytes] = tempfile.TemporaryFile()  # noqa: SIM115 - closed in close()
        held = f"sh -c 'echo {_FORWARD_READY} $$; exec cat >/dev/null'"
        options = (
            "ExitOnForwardFailure=yes",
            "ServerAliveInterval=15",
            "ServerAliveCountMax=4",
            "ControlMaster=no",  # may use the person's shared connection, never becomes one
        )
        try:
            self._process = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                [*runner._command(*options), "-L", self._spec, *runner.ssh.arguments(), held],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self._stderr,
                **_apart(),
            )
        except BaseException:
            self._stderr.close()
            raise
        threading.Thread(target=self._read, name="clio-ssh-forward", daemon=True).start()
        try:
            self._await_ready()
        except BaseException:
            self.close()
            raise

    def _read(self) -> None:
        assert self._process.stdout is not None  # noqa: S101 - opened as a pipe above
        for raw in self._process.stdout:  # a login may print lines of its own first
            words = raw.decode("utf-8", "replace").split()
            if len(words) == 2 and words[0] == _FORWARD_READY and words[1].isdigit():
                self.remote_pid = int(words[1])
                self._ready.set()

    def _await_ready(self) -> None:
        deadline = time.monotonic() + FORWARD_TIMEOUT_S
        while not self._ready.wait(0.1):
            if self._process.poll() is None and time.monotonic() < deadline:
                continue
            self._stderr.seek(0)
            raise self._runner.unavailable(self._stderr.read().decode("utf-8", "replace"))

    @property
    def lost(self) -> bool:
        """Whether the connection ended while this process still wanted it."""

        return self._process.poll() is not None

    def close(self) -> None:
        """End the forward, and wait until its ``ssh`` has exited."""

        process = self._process
        if process.stdin is not None:
            with contextlib.suppress(OSError):
                process.stdin.close()
        for end in (lambda: None, process.terminate, process.kill):
            end()
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(FORWARD_END_S)
                break
        self._stderr.close()
        # Over the person's shared connection the port belongs to that connection.
        cancel = [*self._runner._command(), "-O", "cancel", "-L", self._spec]
        if _listens(self.local_port):
            subprocess.run(  # noqa: S603 - fixed argv, no shell
                [*cancel, *self._runner.ssh.arguments()],
                capture_output=True,
                timeout=CONNECT_TIMEOUT_S,
                check=False,
            )
        if _listens(self.local_port):
            logger.warning(
                "local port %d is still forwarded to %s reason=ssh_forward_not_ended",
                self.local_port,
                self._runner.ssh.host,
            )


def _listens(port: int) -> bool:
    import socket  # noqa: PLC0415

    with socket.socket() as probe:
        probe.settimeout(1.0)
        return probe.connect_ex(("127.0.0.1", port)) == 0


# --------------------------------------------------------------------------- #
# the launcher
# --------------------------------------------------------------------------- #

_FACTS = 'printf "clio-ssh %s %s\\n" "$(uname -s)" "$HOME"'

#: Asks a server the claim does not recognize as an installed CLIO (one started from a
#: Python environment, for example) what it is. Only of this account's own processes.
_IDENTIFY = r"""
pid="$(listener_pid "$port")"
[ -n "$pid" ] && [ "$(stat -c %u "/proc/$pid" 2>/dev/null)" = "$(id -u)" ] || exit 1
# Only what answers as a CLIO does is asked with its own Python, which has its access key.
case "$(curl --noproxy '*' -sS -m 10 "http://127.0.0.1:$port/v1/health")" in {*) ;; *) exit 1 ;; esac
answered="$(cd / && "$(tr '\0' '\n' <"/proc/$pid/cmdline" | head -n 1)" -I -m clio_agent.local_api get /v1/capabilities --port "$port" 2>/dev/null)" ||
  answered="$(curl --noproxy '*' -fsS -m 10 "http://127.0.0.1:$port/v1/capabilities")"
echo; printf '%s\n' "$answered"
"""


def release_install(root: str, version: str) -> CommandSpec:
    """The install step: exactly ``version`` from PyPI, under ``root``.

    The journey over a loopback ``sshd`` replaces this function, and only this one, with a
    step that lays the checkout under test into ``root``.

    Raises:
        ServerStartFailed: This CLIO is a development build, which PyPI does not have.
    """

    from clio_agent.gact.infrastructure.clio_agent_deploy import install_command  # noqa: PLC0415
    from clio_agent.gact.infrastructure.controller_source import controller_commit  # noqa: PLC0415

    commit = controller_commit()
    try:
        if commit is None:
            return install_command(root, version)
        build = f"CLIO {version} from source (commit {commit[:12]})"
    except ValueError:  # a version that is not a release's
        build = f"CLIO {version}"
    raise ServerStartFailed(
        f"This script runs {build}, a development build. A remote CLIO is installed from "
        "PyPI, which has only releases. Install a released CLIO here (pip install -U "
        "clio-agent), or start this build on that machine yourself and run the script again."
    )


class SshLauncher:
    """Finds, starts and stops the CLIO of one ``Remote(Ssh(...))``, for one client.

    Implements :class:`~clio_agent.client.launcher.Launcher`.

    Args:
        ssh: The machine.
        port: The server's port on that machine's loopback.
        install_root: Where CLIO is installed there; ``~`` is the account's home.
        keep: Leave a server this launcher started running.
    """

    def __init__(self, ssh: Ssh, *, port: int, install_root: str, keep: bool) -> None:
        self._runner = SshRunner(ssh)
        self._host = ssh.host
        self._port = port
        self._install_root = install_root
        self._keep = keep
        self._root = ""
        self._installed: str | None = None
        self._launch: RemoteLaunch | None = None
        self._forward: Forward | None = None
        self.address: Address | None = None

    @property
    def place(self) -> str:
        """The server as messages name it."""

        return f"{self._host}, port {self._port}"

    # -- claim -------------------------------------------------------- #

    def claim(self) -> Found | None:
        """The CLIO of this version on the remote port, forwarded to, or ``None``."""

        from clio_agent import __version__  # noqa: PLC0415
        from clio_agent.gact.infrastructure.clio_agent_deploy import (  # noqa: PLC0415
            claim_command,
            parse_claim,
            parse_token,
            token_command,
        )

        self._root = self._resolve_root()
        # Asked as answered: a stopped install under the root is no conflict, the install
        # step reuses or updates it.
        done = self._step(claim_command(self._root, self._port, __version__, answered=True))
        claim = parse_claim(done.stdout) if done.returncode == 0 else None
        if claim is not None and claim.result == "free":
            self._installed = claim.installed_version
            return None
        if claim is None:
            version, holder = self._identify(), ""
        else:
            version = (claim.installed_version or "unknown").partition("+")[0]
            holder = f" (pid {claim.pid}, {claim.owner})"
        if version is None:
            raise ServerClaimFailed(
                f"CLIO cannot use port {self._port} on {self._host}: {_said(done)}. Stop what "
                "holds it there, or choose another port: Remote(Ssh(...), port=...)."
            )
        if claim is not None and claim.health == "unresponsive":
            raise ServerClaimFailed(
                f"A CLIO on {self._host} holds port {self._port}{holder} and does not answer. "
                "Stop it there, or choose another port: Remote(Ssh(...), port=...)."
            )
        if version not in (__version__, "unknown"):  # unknown: its API answers, on connect
            raise ServerClaimFailed(
                f"This script runs on CLIO {__version__}, and port {self._port} on "
                f"{self._host} is held by CLIO {version}{holder}. A script needs a server of "
                f"its own version, and does not stop that one. Install clio-agent=={version} "
                "here, or start one of this version beside it: Remote(Ssh(...), port=..., "
                "install_root=...)."
            )
        root = claim.owner if claim is not None and claim.owner else self._root
        done = self._step(token_command(root, self._port))
        return Found(version, self._connect(token=parse_token(done.stdout)))

    def _resolve_root(self) -> str:
        from clio_agent.gact.infrastructure.models import CommandSpec  # noqa: PLC0415

        done = self._step(CommandSpec(program="bash", args=["-c", _FACTS], timeout_seconds=30))
        found = re.search(r"^clio-ssh (\S+) (/.*)$", done.stdout, re.MULTILINE)
        if found is None:
            raise ServerUnavailable(
                f"{self._host} answers over SSH but ran no command: {_said(done)}. CLIO needs "
                "an account there with bash."
            )
        system, home = found.groups()
        if system != "Linux":
            raise ServerUnavailable(
                f"CLIO is started over SSH only on Linux, and {self._host} runs {system}. "
                "Start CLIO there yourself and connect with Remote(url)."
            )
        root = self._install_root
        return home.rstrip("/") + root[1:] if root.startswith("~") else root

    def _identify(self) -> str | None:
        """The version of the CLIO on the port, when this account runs one."""

        from clio_agent.gact.infrastructure.clio_agent_deploy import _HELPERS  # noqa: PLC0415
        from clio_agent.gact.infrastructure.models import CommandSpec  # noqa: PLC0415

        script = "# clio-deploy:identify\n" + _HELPERS + _IDENTIFY
        args = ["-lc", script, "clio", self._root, str(self._port)]
        done = self._step(CommandSpec(program="bash", args=args, timeout_seconds=30))
        try:
            version = json.loads(_last_line(done.stdout))["versions"]["clio_agent"]
        except (ValueError, KeyError, TypeError):
            return None  # not a CLIO
        return str(version)

    # -- launch ------------------------------------------------------- #

    def launch(self, launch_settings: Mapping[str, str]) -> Address:
        """Install this CLIO version there when it is missing, start it and forward to it."""

        from clio_agent.gact.infrastructure.remote_lifecycle import (  # noqa: PLC0415
            RemoteLaunch,
            start_owned_command,
        )
        from clio_agent.launch_settings import (  # noqa: PLC0415
            STARTED_BY_SCRIPT_ENV,
            STOP_WITH_LAST_CLIENT_ENV,
        )

        self._install()
        token = secrets.token_urlsafe(32)
        env = {
            **launch_settings,
            "CLIO_GACT_BEARER_TOKEN": token,
            (STARTED_BY_SCRIPT_ENV if self._keep else STOP_WITH_LAST_CLIENT_ENV): "1",
        }
        # Recorded first: an interrupt from here on must stop what the step starts.
        self._launch = RemoteLaunch(
            self._root, self._port, secrets.token_hex(16), target_label=self._host
        )
        done = self._step(start_owned_command(self._launch), env)
        if done.returncode != 0:
            raise start_failed(
                f"{done.stdout}\n{done.stderr}",
                f"CLIO is installed on {self._host} in {self._root} and did not start: "
                f"{_said(done)}",
            )
        return self._connect(token)

    def _install(self) -> None:
        from clio_agent import __version__  # noqa: PLC0415
        from clio_agent.gact.infrastructure.controller_source import (  # noqa: PLC0415
            deployment_version,
        )

        if self._installed == deployment_version(__version__):
            return
        spec = release_install(self._root, __version__)
        over = f" (replacing {self._installed}; its data stays)" if self._installed else ""
        print(
            f"clio: installing CLIO {__version__} on {self._host} in {self._root}{over}; this "
            "takes a few minutes, once...",
            file=sys.stderr,
            flush=True,
        )
        done = self._step(spec)
        if done.returncode != 0:
            raise ServerStartFailed(
                f"CLIO {__version__} could not be installed on {self._host} in {self._root}: "
                f"{_said(done)}"
            )

    # -- both --------------------------------------------------------- #

    def _step(
        self, spec: CommandSpec, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        try:
            return self._runner.run(spec, env)
        except subprocess.TimeoutExpired as exc:
            raise ServerStartFailed(
                f"A step on {self._host} did not finish in {exc.timeout:.0f} s. Look at that "
                f"machine, then run the script again; CLIO's files there are in "
                f"{self._root or self._install_root}."
            ) from None  # the command line it carries is a page of encoded script

    def _connect(self, token: str | None) -> Address:
        self._forward = self._runner.forward(self._port)
        url = f"http://127.0.0.1:{self._forward.local_port}"
        self.address = Address(url, token, self._forward.remote_pid)
        return self.address

    # -- stop --------------------------------------------------------- #

    def stop(self, *, in_use: bool = False) -> dict[str, Any] | None:
        """Stop the server :meth:`launch` started, unless kept or in use; end the forward."""

        launch, self._launch = self._launch, None
        forward, self._forward = self._forward, None
        try:
            if forward is not None and forward.lost:
                logger.warning(
                    "the SSH connection to %s was lost during the run reason=ssh_forward_lost",
                    self._host,
                )
            if launch is None:
                return None
            if self._keep and self.address is not None:
                return {"reason": "kept"}
            if in_use:
                logger.info("the CLIO on %s stays up for its other clients", self.place)
                return {"reason": "in_use"}
            return self._stop_server(launch)
        finally:
            if forward is not None:
                forward.close()

    def _stop_server(self, launch: RemoteLaunch) -> dict[str, Any]:
        from clio_agent.gact.infrastructure.remote_lifecycle import (  # noqa: PLC0415
            stop_owned_command,
        )

        try:
            for _ in range(2):  # it may be stopping by itself, and be gone half-way through
                done = self._step(stop_owned_command(launch))
                if done.returncode == 0:
                    return {"reason": "stopped"}
                time.sleep(1.0)
            said = _said(done)
        except ServerSetupError as exc:
            said = str(exc)
        logger.warning(
            "the CLIO this script started on %s was not stopped reason=remote_stop_failed "
            "error=%s; it stops itself once it notices that the script is gone, unless "
            "keep=True. To stop it by hand, there: CLIO_PREFIX=%s CLIO_AGENT_HOME=%s/user "
            "%s/bin/clio --port %d stop",
            self.place,
            said,
            launch.root,
            launch.root,
            launch.root,
            launch.port,
        )
        return {"reason": "remote_stop_failed", "error": said}


def _said(done: subprocess.CompletedProcess[str]) -> str:
    """The one line of a failed step that names its cause."""

    line = _last_line(done.stdout) or _last_line(done.stderr)
    return line.rstrip(".") or f"it exited with {done.returncode} and printed nothing"


__all__ = ["ServerClaimFailed", "Ssh", "SshLauncher", "SshRunner", "SshUnavailable"]
