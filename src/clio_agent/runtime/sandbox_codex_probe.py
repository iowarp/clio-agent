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

import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import time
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
    from an open file and need no link. A machine like that does not show what Ubuntu 22.04 does.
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
#: Codex's fence did not start a confined child here, though this computer lets a program make
#: the namespaces it needs: something is wrong with the check or with what CLIO asked for.
REASON_CODEX_LINUX_CHECK_FAILED = "codex_linux_fence_check_failed"
#: The first two steps of bubblewrap. AppArmor's restriction allows the first alone.
_NAMESPACES = (
    "import ctypes, os, sys\n"
    "os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)\n"
    "mount = ctypes.CDLL(None, use_errno=True).mount\n"
    "sys.exit(mount(b'none', b'/', None, 0x4000 | 0x40000, None) != 0)\n"  # MS_REC | MS_PRIVATE
)
#: The fence started a child, but that child still shared the host network: it reached a
#: host loopback listener directly, or Codex's managed proxy was not active. Egress through
#: CLIO's proxy is then only cooperative and is recorded as such.
REASON_CODEX_LINUX_NET_UNISOLATED = "codex_linux_net_unisolated"
_FENCE_PROBE_TIMEOUT_S = 20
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


def _run_witness(
    binary: str,
    allow: str,
    code: Sequence[str],
    *,
    platform: str,
    timeout: float = _FENCE_PROBE_TIMEOUT_S,
) -> ProbeRun:
    """Run CLIO's Python on ``code`` inside the fence real spawns get, writing in ``allow``."""
    from .sandbox_codex import (  # noqa: PLC0415 - sandbox_codex imports this
        compose_codex_spawn,
        composed_layer,
        release_codex_layer,
    )

    command, args = compose_codex_spawn(
        [allow], sys.executable, ["-I", "-c", *code], binary=binary, platform=platform
    )
    try:
        return run_probe([command, *args], timeout=timeout)
    finally:
        release_codex_layer(composed_layer(args))


def namespaces_allowed() -> bool:
    """Whether a program here may make the user and mount namespaces that bubblewrap needs."""
    return run_probe([sys.executable, "-I", "-S", "-c", _NAMESPACES], timeout=10).returncode == 0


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
            run = _run_witness(binary, allow, [_LINUX_NET_WITNESS, port], platform="linux")
            if run.returncode == 0 and (Path(allow) / "started").is_file():
                if (Path(allow) / "net-isolated").is_file():
                    return EnforcementVerdict(True, "codex_linux_fence_verified", net_isolated=True)
                reached = (Path(allow) / "net-reached").is_file()
                detail = (
                    "the fenced child reached the host loopback directly"
                    if reached
                    else "Codex's managed network proxy was not active in the fenced child"
                )
                return EnforcementVerdict(True, REASON_CODEX_LINUX_NET_UNISOLATED, detail)
            detail = run.describe()
        possible = namespaces_allowed()
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        possible, detail = True, f"the check could not run: {exc!r}"
    reason = REASON_CODEX_LINUX_CHECK_FAILED if possible else REASON_CODEX_LINUX_FENCE_UNAVAILABLE
    return EnforcementVerdict(False, reason, detail)


#: Codex's fence did not show on this Mac that a child cannot leave the computer directly, so
#: its egress through CLIO's proxy is recorded as cooperative only.
REASON_CODEX_MACOS_NET_UNPROVEN = "codex_macos_net_unproven"
#: Seatbelt refuses with EPERM before a packet leaves. Any other end, a timeout or no route,
#: says nothing about the fence. The address is reserved for documentation: nobody answers.
_MACOS_NET_WITNESS = (
    "import os, socket\n"
    "try:\n"
    "    socket.create_connection(('192.0.2.1', 9), 3).close()\n"
    "except PermissionError:\n"
    "    if os.environ.get('CODEX_NETWORK_PROXY_ACTIVE') == '1':\n"
    "        open('net-isolated', 'w').close()\n"
    "except OSError:\n"
    "    pass\n"
)


def probe_codex_macos_net(binary: str) -> EnforcementVerdict:
    """Whether Seatbelt keeps a child on this Mac from leaving it past the proxy (never raises).

    The fence is used either way, since its write rules do not depend on this. What the probe
    decides is whether CLIO says that the network is enforced.
    """
    try:
        with tempfile.TemporaryDirectory(
            prefix="clio-agent-codex-probe-", ignore_cleanup_errors=True
        ) as allow:
            allow = str(Path(allow).resolve())
            run = _run_witness(binary, allow, [_MACOS_NET_WITNESS], platform="darwin")
            if (Path(allow) / "net-isolated").is_file():
                return EnforcementVerdict(True, "codex_macos_net_verified", net_isolated=True)
            detail = f"a direct connection was not refused by the fence ({run.describe()})"
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        detail = f"the check could not run: {exc!r}"
    return EnforcementVerdict(True, REASON_CODEX_MACOS_NET_UNPROVEN, detail)


#: What the fence did to a program on Windows' restricted accounts that ignores the proxy.
REASON_CODEX_WINDOWS_NET_VERIFIED = "codex_windows_net_verified"
REASON_CODEX_WINDOWS_NET_OPEN = "codex_windows_net_open"
#: Connections are refused, and Windows' name service still looks names up for the account: what a
#: name carries gets out. Nothing CLIO can set up without a service of its own closes that.
REASON_CODEX_WINDOWS_NAMES_OPEN = "codex_windows_names_open"
REASON_CODEX_WINDOWS_NET_UNPROVEN = "codex_windows_net_unproven"
#: Codex may set a new account up first.
_WINDOWS_NET_PROBE_TIMEOUT_S = 60
#: A name that is always there.
_WINDOWS_NET_NAME = "example.com"
#: A firewall refuses the address reserved for documentation at once (WSAEACCES), and without
#: one it times out. A port of this computer would show nothing: Windows' firewall lets a
#: program reach those.
_WINDOWS_NET_WITNESS = (
    "import socket, sys\n"
    "try:\n"
    "    socket.create_connection(('192.0.2.1', 9), 5).close()\n"
    "    found = 'open'\n"
    "except OSError as error:\n"
    "    found = 'refused' if getattr(error, 'winerror', None) == 10013 else 'open'\n"
    "if found == 'refused':\n"
    "    try:\n"
    f"        socket.getaddrinfo('{_WINDOWS_NET_NAME}', 443)\n"
    "        found = 'names'\n"
    "    except OSError:\n"
    "        pass\n"
    "with open(sys.argv[1], 'w') as out:\n"
    "    out.write(found)\n"
)


def codex_setup_record() -> Path:
    """What Codex wrote down of its own setup of the accounts."""
    return codex_home_dir() / ".sandbox" / "setup_marker.json"


def codex_firewalled() -> bool:
    """Whether the account with firewall rules can be used: Codex set it up with this computer's
    loopback open, where CLIO's proxy is. Without that it would reach nothing at all."""
    try:
        said = json.loads(codex_setup_record().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(said, dict) and said.get("allow_local_binding") is True


#: Held by Codex's own helper while it opens the person's folders to the accounts.
_READS_MUTEX = "Local\\CodexSandboxReadAcl"


def codex_reads_settled(timeout: float = 120.0) -> bool:
    """Wait until Codex has given its accounts their reads; ``False`` if it still does after
    ``timeout`` seconds.

    Its setup leaves that to a program of its own and ends before it does, so the access lists of
    the person's folders go on changing for a while."""
    if sys.platform != "win32":
        return True
    import ctypes  # noqa: PLC0415 - Windows only

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenMutexW.restype, kernel.OpenMutexW.argtypes = (
        ctypes.c_void_p,
        [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p],
    )
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    deadline = time.monotonic() + timeout
    while True:
        handle = kernel.OpenMutexW(0x00100000, 0, _READS_MUTEX)  # SYNCHRONIZE
        if not handle and ctypes.get_last_error() == 2:  # no such mutex
            return True
        if handle:
            kernel.CloseHandle(handle)
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)


def probe_codex_windows_net(binary: str) -> tuple[bool, str]:
    """Whether the restricted accounts reach other computers only through the proxy.

    Returns:
        ``(held, reason)``. It holds only when a program in the fence was refused and the same
        program outside it was not: a computer that refuses everybody proves nothing.
    """
    try:
        with tempfile.TemporaryDirectory(
            prefix="clio-agent-codex-net-", ignore_cleanup_errors=True
        ) as allow:
            inside, outside = Path(allow) / "inside", Path(allow) / "outside"
            code = [_WINDOWS_NET_WITNESS, str(inside)]
            limit = _WINDOWS_NET_PROBE_TIMEOUT_S
            run = _run_witness(binary, allow, code, platform="win32", timeout=limit)
            if not inside.is_file():
                raise OSError(f"the program in the fence said nothing ({run.describe()})")
            if (found := inside.read_text(encoding="utf-8")) != "refused":
                names = found == "names"
                return False, (
                    REASON_CODEX_WINDOWS_NAMES_OPEN if names else REASON_CODEX_WINDOWS_NET_OPEN
                )
            argv = [sys.executable, "-I", "-c", _WINDOWS_NET_WITNESS, str(outside)]
            run = run_probe(argv, timeout=limit)
            if outside.is_file() and outside.read_text(encoding="utf-8") == "open":
                return True, REASON_CODEX_WINDOWS_NET_VERIFIED
            detail = f"a program outside the fence was refused too ({run.describe()})"
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        detail = f"the check could not run: {exc!r}"
    logger.warning(
        "codex fence network unproven reason=%s detail=%s",
        REASON_CODEX_WINDOWS_NET_UNPROVEN,
        detail,
    )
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
    "REASON_CODEX_LINUX_CHECK_FAILED",
    "REASON_CODEX_LINUX_FENCE_UNAVAILABLE",
    "REASON_CODEX_LINUX_NET_UNISOLATED",
    "REASON_CODEX_MACOS_NET_UNPROVEN",
    "REASON_CODEX_WINDOWS_NAMES_OPEN",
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
    "namespaces_allowed",
    "probe_codex_linux_fence",
    "probe_codex_macos_net",
    "probe_codex_windows_net",
    "run_probe",
]
