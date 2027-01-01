"""Run one Codex qualification probe and keep what Codex said about it.

The Windows qualification probes (native MXC in :mod:`sandbox_codex_mxc`, the
legacy elevated fence in :mod:`sandbox_codex`) and the Linux bubblewrap probe
(:func:`probe_codex_linux_fence`) launch ``codex sandbox`` and judge it by file
witnesses. This module owns the launch, so a failure keeps Codex's own
explanation instead of a bare exit code:

- stderr goes to an anonymous temporary file, never a pipe: Codex hands handles to
  background helpers, and a pipe would keep the wait open after the command ends;
- a timeout kills the whole process tree before the caller's temporary folders are
  removed, so the timeout stays the reported failure instead of a cleanup error.
"""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

logger = logging.getLogger(__name__)

#: The most of Codex's stderr kept for a receipt, a log line or a message.
STDERR_TAIL_CHARS = 1500
#: What a person does after a failed qualification, in Desktop or in a terminal.
RETRY_SETUP_ACTION = (
    "Retry Set up protected execution (Infrastructure > CLIO hosts > Protected execution), "
    "or run `clio sandbox setup`."
)


@dataclass(frozen=True)
class ProbeRun:
    """What one probe launch did: its exit code, or that it ran out of time."""

    returncode: int | None
    timed_out: bool
    stderr: str

    def describe(self) -> str:
        """One line for a log or a message: how it ended, then what Codex printed."""
        ending = "timed out" if self.timed_out else f"exited {self.returncode}"
        return f"codex {ending}: {self.stderr}" if self.stderr else f"codex {ending}"


class EnforcementVerdict(tuple[bool, str]):
    """``(enforced, reason)`` that also carries the probe's ``detail`` for the message.

    It unpacks like the plain pair, so injected verifiers returning a tuple still fit.
    ``net_isolated`` is set only by a probe that saw the fence refuse a child the network
    past the proxy.
    """

    detail: str
    net_isolated: bool

    def __new__(
        cls, enforced: bool, reason: str, detail: str = "", *, net_isolated: bool = False
    ) -> EnforcementVerdict:
        verdict = super().__new__(cls, (enforced, reason))
        verdict.detail = detail
        verdict.net_isolated = net_isolated
        return verdict


def codex_home_dir() -> Path:
    """The codex home CLIO writes its ``-p`` layers into (``$CODEX_HOME``, else ``~/.codex``)."""
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def codex_home_env() -> dict[str, str]:
    """``CODEX_HOME`` for a codex child when the caller left it unset (``{}`` otherwise).

    CLIO resolves ``~`` from the environment, but codex without ``CODEX_HOME`` resolves its
    home from the OS profile. When they differ (a redirected ``USERPROFILE``/``HOME``) codex
    cannot find the layer CLIO wrote and fails with "default_permissions requires a
    [permissions] table". Naming the home CLIO used keeps both on one directory.
    """
    if os.environ.get("CODEX_HOME"):
        return {}
    return {"CODEX_HOME": str(codex_home_dir())}


def codex_helper_folders() -> tuple[Path, ...]:
    """Where Codex puts the program that starts a child inside its Linux fence.

    Every launch makes a folder ``<codex home>/tmp/arg0*/codex-arg0*`` with a link named
    ``codex-linux-sandbox`` to Codex itself. With a bubblewrap before 0.9, which has no
    ``--argv0``, the fence starts that link from inside, so a child whose read rules close the
    Codex home cannot start unless these folders stay open. They hold links and lock files
    only. A newer bubblewrap, and the one Codex brings for a computer without any, start Codex
    from an open file and need no link; Codex makes none either when its home is in the
    temporary folder. A machine like that does not show what Ubuntu 22.04 does.
    """
    return tuple(p.resolve() for p in codex_home_dir().glob("tmp/arg0*") if p.is_dir())


def run_probe(argv: Sequence[str], *, timeout: float, creationflags: int = 0) -> ProbeRun:
    """Run ``argv`` with no stdout, stderr captured to a file, and a hard deadline."""
    with tempfile.TemporaryFile("w+b") as stderr:
        process = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            creationflags=creationflags,
            env={**os.environ, **codex_home_env()},
        )
        try:
            returncode: int | None = process.wait(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            kill_tree(process.pid)
            process.wait()
            returncode, timed_out = None, True
        stderr.seek(0)
        return ProbeRun(returncode, timed_out, _tail(stderr.read()))


def kill_tree(pid: int) -> None:
    """Kill a probe and every descendant it started; ones already gone are skipped."""
    try:
        root = psutil.Process(pid)
        processes = [*root.children(recursive=True), root]
    except psutil.NoSuchProcess:
        return
    for process in processes:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            continue
    psutil.wait_procs(processes, timeout=5)


#: Codex is installed on Linux but its bubblewrap fence cannot start a confined child here
#: (typically: unprivileged user namespaces are disabled or blocked by seccomp/AppArmor).
REASON_CODEX_LINUX_FENCE_UNAVAILABLE = "codex_linux_fence_unavailable"
#: The fence started a child, but that child still shared the host network: it reached a
#: host loopback listener directly, or Codex's managed proxy was not active. Egress through
#: CLIO's proxy is then only cooperative and is recorded as such.
REASON_CODEX_LINUX_NET_UNISOLATED = "codex_linux_net_unisolated"
_LINUX_FENCE_PROBE_TIMEOUT_S = 20
#: Run inside the fence: mark the start, then try the host listener directly. Only a refused
#: connect inside Codex's managed proxy proves the child has no route but the proxy.
_LINUX_NET_WITNESS = (
    "import os, socket, sys\n"
    "open('started', 'w').close()\n"
    "try:\n"
    "    socket.create_connection(('127.0.0.1', int(sys.argv[1])), 3).close()\n"
    "    open('net-reached', 'w').close()\n"
    "except OSError:\n"
    "    if os.environ.get('CODEX_NETWORK_PROXY_ACTIVE') == '1':\n"
    "        open('net-isolated', 'w').close()\n"
)


def probe_codex_linux_fence(binary: str) -> EnforcementVerdict:
    """Prove Codex can launch a confined child on this Linux host (never raises).

    Codex wraps children in bubblewrap, which needs a new user namespace. Containers with
    the default seccomp profile and hosts that restrict unprivileged user namespaces refuse
    that, and every wrapped tool would then fail at spawn. The probe runs CLIO's Python through
    the same composition real spawns use and requires it to write a witness inside its root.

    The same child also tries to reach a listener on the host's loopback without the proxy.
    ``net_isolated`` is true only when that fails inside Codex's managed proxy, so CLIO claims
    proxy-enforced egress only where the child has no other route out.
    """
    from .sandbox_codex import (  # noqa: PLC0415 - sandbox_codex imports this
        compose_codex_spawn,
        composed_layer,
        release_codex_layer,
    )

    try:
        with (
            tempfile.TemporaryDirectory(
                prefix="clio-agent-codex-probe-", ignore_cleanup_errors=True
            ) as allow,
            socket.socket() as listener,
        ):
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = str(listener.getsockname()[1])
            command, args = compose_codex_spawn(
                [allow],
                sys.executable,
                ["-I", "-c", _LINUX_NET_WITNESS, port],
                binary=binary,
                platform="linux",
            )
            run = run_probe([command, *args], timeout=_LINUX_FENCE_PROBE_TIMEOUT_S)
            release_codex_layer(composed_layer(args))
            if run.returncode == 0 and (Path(allow) / "started").is_file():
                if (Path(allow) / "net-isolated").is_file():
                    return EnforcementVerdict(True, "codex_linux_fence_verified", net_isolated=True)
                reached = (Path(allow) / "net-reached").is_file()
                detail = (
                    "the fenced child reached the host loopback directly"
                    if reached
                    else "Codex's managed network proxy was not active in the fenced child"
                )
                logger.warning(
                    "codex fence shares the host network reason=%s detail=%s",
                    REASON_CODEX_LINUX_NET_UNISOLATED,
                    detail,
                )
                return EnforcementVerdict(True, REASON_CODEX_LINUX_NET_UNISOLATED, detail)
            return EnforcementVerdict(False, REASON_CODEX_LINUX_FENCE_UNAVAILABLE, run.describe())
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return EnforcementVerdict(
            False, REASON_CODEX_LINUX_FENCE_UNAVAILABLE, f"the check could not run: {exc!r}"
        )


#: What the fence did to a program on Windows' restricted accounts that ignores the proxy.
REASON_CODEX_WINDOWS_NET_VERIFIED = "codex_windows_net_verified"
REASON_CODEX_WINDOWS_NET_OPEN = "codex_windows_net_open"
REASON_CODEX_WINDOWS_NET_UNPROVEN = "codex_windows_net_unproven"
#: Codex may set a new account up first.
_WINDOWS_NET_PROBE_TIMEOUT_S = 60
#: Connect to an address reserved for documentation (RFC 5737), which reaches nobody: a firewall
#: refuses that at once (WSAEACCES), and without one it times out. A port of this computer
#: would show nothing, since Windows' firewall lets a program reach those.
_WINDOWS_NET_WITNESS = """
import socket, sys
try:
    socket.create_connection(("192.0.2.1", 443), 5).close()
    found = "open"
except OSError as error:
    found = "refused" if getattr(error, "winerror", None) == 10013 else "open"
with open(sys.argv[1], "w") as out:
    out.write(found)
"""


def probe_codex_windows_net(binary: str) -> tuple[bool, str]:
    """Whether the restricted accounts reach other computers only through the proxy.

    Returns:
        ``(held, reason)``. It holds only when a program in the fence was refused and the same
        program outside it was not: a computer that refuses everybody proves nothing.
    """
    from .sandbox_codex import (  # noqa: PLC0415 - sandbox_codex imports this
        compose_codex_spawn,
        composed_layer,
        release_codex_layer,
    )

    found: list[str] = []
    try:
        with tempfile.TemporaryDirectory(
            prefix="clio-agent-codex-net-", ignore_cleanup_errors=True
        ) as allow:
            for place in ("inside", "outside"):
                report = Path(allow) / place
                program = ["-I", "-S", "-c", _WINDOWS_NET_WITNESS, str(report)]
                argv = [sys.executable, *program]
                layer = ""
                if place == "inside":
                    command, args = compose_codex_spawn(
                        [allow],
                        sys.executable,
                        program,
                        binary=binary,
                        platform="win32",
                        windows_sandbox="elevated",
                    )
                    argv, layer = [command, *args], composed_layer(args)
                try:
                    run = run_probe(argv, timeout=_WINDOWS_NET_PROBE_TIMEOUT_S)
                finally:
                    if layer:
                        release_codex_layer(layer)
                if not report.is_file():
                    raise OSError(f"the program {place} the fence said nothing ({run.describe()})")
                found.append(report.read_text(encoding="utf-8"))
                if found == ["open"]:
                    return False, REASON_CODEX_WINDOWS_NET_OPEN
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.warning(
            "codex fence network unproven reason=%s error=%s",
            REASON_CODEX_WINDOWS_NET_UNPROVEN,
            exc,
        )
        return False, REASON_CODEX_WINDOWS_NET_UNPROVEN
    if found == ["refused", "open"]:
        return True, REASON_CODEX_WINDOWS_NET_VERIFIED
    return False, REASON_CODEX_WINDOWS_NET_UNPROVEN


def mxc_summary(mxc: dict[str, Any]) -> str:
    """The native MXC outcome as a sentence for a failure message ('' when not tried)."""
    if not mxc.get("reason"):
        return ""
    detail = f": {mxc['detail']}" if mxc.get("detail") else ""
    return f"Native MXC ({mxc['reason']}){detail}. "


def _tail(raw: bytes) -> str:
    text = " ".join(raw.decode("utf-8", errors="replace").split())
    return text if len(text) <= STDERR_TAIL_CHARS else "..." + text[-STDERR_TAIL_CHARS:]


__all__ = [
    "REASON_CODEX_LINUX_FENCE_UNAVAILABLE",
    "REASON_CODEX_LINUX_NET_UNISOLATED",
    "REASON_CODEX_WINDOWS_NET_OPEN",
    "REASON_CODEX_WINDOWS_NET_UNPROVEN",
    "REASON_CODEX_WINDOWS_NET_VERIFIED",
    "RETRY_SETUP_ACTION",
    "STDERR_TAIL_CHARS",
    "EnforcementVerdict",
    "ProbeRun",
    "codex_helper_folders",
    "kill_tree",
    "mxc_summary",
    "probe_codex_linux_fence",
    "probe_codex_windows_net",
    "run_probe",
]
