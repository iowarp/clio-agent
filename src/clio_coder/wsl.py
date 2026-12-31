"""Interim Windows WSL2 launcher, strict readiness probe, and two-way path mapping.

Checks are deliberately strict:
1. ``wsl.exe`` exists and runs -> otherwise ``Needs WSL``.
2. A WSL2 distro exists (respecting ``CLIO_CODER_WSL_DISTRO``) -> otherwise
   ``Needs a WSL2 distro``.
3. The pinned Linux ``fx`` binary exists inside that distro and matches its
   pinned SHA-256 -> otherwise ``Needs pinned fx in <distro>``.
4. The guest Python supervisor runs with either Landlock or bubblewrap.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import logging
import os
import platform as std_platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PureWindowsPath
from typing import Any

from clio_agent.runtime.certificates import tls_context
from clio_coder import git_ops
from clio_coder.fx_packaging import (
    FX_RELEASE_MANIFEST,
    FX_RELEASE_VERSION,
    UNAVAILABLE_FOR_PLATFORM,
    install_verified_fx_binary,
    verify_file_sha256,
)
from clio_coder.types import CoderError

logger = logging.getLogger(__name__)

DEFAULT_WSL_DISTRO = "clio-coder"
WSL_ROOTFS_VERSION = "26.04.1"

WSL_UNAVAILABLE = "wsl_unavailable"
WSL_DISTRO_MISSING = "wsl_distro_missing"
WSL_PROBE_FAILED = "wsl_probe_failed"
WSL_GIT_UNSUPPORTED = "wsl_git_version_unsupported"
WSL_PYTHON_MISSING = "wsl_python_missing"
HOST_GIT_UNSUPPORTED = "host_git_version_unsupported"
WSL_CONFINEMENT_UNAVAILABLE = "wsl_confinement_unavailable"
FX_MISSING = "fx_missing_in_wsl"
FX_CHECKSUM = "packaged_checksum_mismatch"
WSL_STATE_UNAVAILABLE = "wsl_state_home_unavailable"
WSL_CLEANUP_FAILED = "wsl_session_home_cleanup_failed"
CONFINEMENT_ERROR_SENTINEL = "CLIO_CONFINEMENT_ERROR:"
CONFINEMENT_ERROR_EXIT_CODE = 125


@dataclass(frozen=True)
class WslRootfsAsset:
    """Pinned Linux rootfs tarball for CLIO's dedicated WSL2 distro (bootstrapped via apt with Git >= 2.48)."""

    platform_key: str
    url: str
    sha256: str
    distro_label: str


# Official Canonical Ubuntu 26.04.1 LTS ubuntu-base rootfs tarballs (glibc; bootstrap installs Git >= 2.48 via apt).
WSL_ROOTFS_MANIFEST: dict[str, WslRootfsAsset] = {
    "linux-x86_64": WslRootfsAsset(
        platform_key="linux-x86_64",
        url=(
            "https://cdimage.ubuntu.com/ubuntu-base/releases/26.04/release/"
            "ubuntu-base-26.04.1-base-amd64.tar.gz"
        ),
        sha256="a496a960472ce474a59590b8987d3a1135d3cbef1991f3b1abe8cacfea8bf85a",
        distro_label=f"Ubuntu {WSL_ROOTFS_VERSION} LTS (amd64)",
    ),
    "linux-arm64": WslRootfsAsset(
        platform_key="linux-arm64",
        url=(
            "https://cdimage.ubuntu.com/ubuntu-base/releases/26.04/release/"
            "ubuntu-base-26.04.1-base-arm64.tar.gz"
        ),
        sha256="5a1906794ced63a71a8119c3f211ef5f0bbe0a243001b4bbd41fdf80c5b219fd",
        distro_label=f"Ubuntu {WSL_ROOTFS_VERSION} LTS (arm64)",
    ),
}

_ROOTFS_BOOTSTRAP_SCRIPT = """set -e
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends git python3 python3-venv ca-certificates
rm -rf /var/lib/apt/lists/*
git --version | head -n 1
"""

_CONFINEMENT_FIX = (
    "Install python3 on a WSL2 kernel >= 5.13 with Landlock enabled, "
    "or install bubblewrap (sudo apt install bubblewrap) in the WSL2 distro."
)
_WINDOWS_DRIVE_RE = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$")
_WSL_SHARE_RE = re.compile(r"^[\\/]{2}wsl(?:\$|\.localhost)[\\/]([^\\/]+)(?:[\\/](.*))?$", re.I)
_WSL_MNT_RE = re.compile(r"^/mnt/([a-z])(?:/(.*))?$")
_WSL_LIST_VERBOSE_RE = re.compile(r"^\*?\s*(?P<name>.+?)\s+(?P<state>\S+)\s+(?P<version>\d+)\s*$")
_PROBE_TIMEOUT_S = 20.0

_CACHE = '"${XDG_CACHE_HOME:-$HOME/.cache}/clio-coder/fx/%s/$k"' % FX_RELEASE_VERSION
_KEY = 'case "$(uname -m)" in x86_64|amd64) k=linux-x86_64 ;; aarch64|arm64) k=linux-arm64 ;; *) k= ;; esac'
_LANDLOCK_PROBE_PY = (
    "import ctypes, os\n"
    "libc = ctypes.CDLL(None, use_errno=True)\n"
    "libc.syscall.restype = ctypes.c_long\n"
    "abi = libc.syscall(ctypes.c_long(444), None, ctypes.c_size_t(0), ctypes.c_uint(1))\n"
    "assert abi >= 1\n"
    "attr = ctypes.c_uint64(1 << 1)\n"
    "rs = libc.syscall(ctypes.c_long(444), ctypes.byref(attr), ctypes.c_size_t(8), ctypes.c_uint(0))\n"
    "assert rs >= 0\n"
    "fd = os.open('/tmp', os.O_PATH | os.O_CLOEXEC)\n"
    "PB = type('PB', (ctypes.Structure,), {'_pack_': 1, '_fields_': [('a', ctypes.c_uint64), ('p', ctypes.c_int32)]})\n"
    "pb = PB(1 << 1, fd)\n"
    "rc_add = libc.syscall(ctypes.c_long(445), ctypes.c_int(rs), ctypes.c_uint(1), ctypes.byref(pb), ctypes.c_uint(0))\n"
    "os.close(fd)\n"
    "rc_nnp = libc.prctl(ctypes.c_int(38), ctypes.c_ulong(1), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0))\n"
    "rc_res = libc.syscall(ctypes.c_long(446), ctypes.c_int(rs), ctypes.c_uint(0)) if (rc_add == 0 and rc_nnp == 0) else -1\n"
    "os.close(rs)\n"
    "raise SystemExit(0 if rc_res == 0 else 1)\n"
)
_LANDLOCK_PROBE_B64 = base64.b64encode(_LANDLOCK_PROBE_PY.encode("utf-8")).decode("ascii")
_LANDLOCK_PROBE_RUNNER = "import base64,sys;exec(base64.b64decode(sys.argv[1]))"
_PROBE = f"""
printf 'distro=%s\\n' "$WSL_DISTRO_NAME"
printf 'git_version=%s\\n' "$(git --version 2>/dev/null | head -n 1)"
{_KEY}
printf 'key=%s\\n' "$k"
c={_CACHE}/fx
if [ -f "$c" ] && [ -x "$c" ]; then
  printf 'fx=%s\\n' "$c"
  printf 'sha=%s\\n' "$(sha256sum "$c" | cut -d' ' -f1)"
  printf 'version=%s\\n' "$("$c" --version 2>&1 | head -n 1)"
fi
py=/usr/bin/python3
bw=$(command -v bwrap 2>/dev/null || true)
if ! "$py" -I -S -c 'import selectors, socket; socket.SO_PEERCRED' 2>/dev/null; then
  printf 'fence=missing_python\\n'
elif "$py" -I -S -c '{_LANDLOCK_PROBE_RUNNER}' "$1" 2>/dev/null; then
  printf 'fence=landlock\\n'
  printf 'fence_bin=%s\\n' "$py"
elif [ -n "$bw" ] && "$bw" --ro-bind / / --dev /dev --proc /proc -- true 2>/dev/null; then
  printf 'fence=bwrap\\n'
  printf 'fence_bin=%s\\n' "$bw"
else
  printf 'fence=none\\n'
fi
"""

_LANDLOCK_SHIM_NAME = "_clio_landlock_exec.py"
_LANDLOCK_SHIM_SOURCE = '''"""Self-contained Linux Landlock write-fence shim for WSL2 clio-coder."""
import ctypes, os, sys

_NR_CREATE_RULESET = 444
_NR_ADD_RULE = 445
_NR_RESTRICT_SELF = 446
_LANDLOCK_RULE_PATH_BENEATH = 1
_LANDLOCK_CREATE_RULESET_VERSION = 1
_PR_SET_NO_NEW_PRIVS = 38
_FS_WRITE_FILE = 1 << 1
_FS_REFER = 1 << 13
_HANDLED_WRITE = (
    (1 << 1) | (1 << 4) | (1 << 5) | (1 << 6) | (1 << 7)
    | (1 << 8) | (1 << 9) | (1 << 10) | (1 << 11) | (1 << 12)
)
_DEV_NODES = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom", "/dev/tty")
_ERROR_SENTINEL = "CLIO_CONFINEMENT_ERROR:"
_ERROR_EXIT_CODE = 125


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def _fail(reason, msg):
    sys.stderr.write(f"{_ERROR_SENTINEL}{reason}:{msg}\\n")
    raise SystemExit(_ERROR_EXIT_CODE)


def main():
    argv = sys.argv[1:]
    if "--" not in argv:
        _fail("invalid_argv", "missing '--' separator")
    sep = argv.index("--")
    roots = [p for p in argv[:sep] if p]
    cmd = argv[sep + 1 :]
    if not cmd:
        _fail("invalid_argv", "empty target argv")
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    abi = int(libc.syscall(ctypes.c_long(_NR_CREATE_RULESET), None, ctypes.c_size_t(0), ctypes.c_uint(_LANDLOCK_CREATE_RULESET_VERSION)))
    if abi < 1:
        _fail("landlock_unavailable", f"landlock unavailable (abi={abi})")
    handled = _HANDLED_WRITE | (_FS_REFER if abi >= 2 else 0)
    attr = _RulesetAttr(handled_access_fs=handled)
    rs_fd = int(libc.syscall(ctypes.c_long(_NR_CREATE_RULESET), ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint(0)))
    if rs_fd < 0:
        _fail("ruleset_create_failed", f"landlock_create_ruleset errno={ctypes.get_errno()}")

    def allow_path(path, access, required=False):
        try:
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        except OSError as exc:
            if required:
                _fail("open_write_root_failed", f"cannot open required write root {path!r}: {exc}")
            return
        try:
            pb = _PathBeneathAttr(allowed_access=access, parent_fd=fd)
            rc = int(libc.syscall(ctypes.c_long(_NR_ADD_RULE), ctypes.c_int(rs_fd), ctypes.c_uint(_LANDLOCK_RULE_PATH_BENEATH), ctypes.byref(pb), ctypes.c_uint(0)))
            if rc < 0:
                _fail("add_rule_failed", f"landlock_add_rule({path}) errno={ctypes.get_errno()}")
        finally:
            os.close(fd)

    if not roots:
        _fail("missing_write_root", "no writable roots supplied")
    for root in roots:
        if not os.path.exists(root):
            _fail("missing_write_root", f"required write root does not exist: {root!r}")
        allow_path(root, handled, required=True)
    if os.path.isdir("/dev/shm"):
        allow_path("/dev/shm", handled, required=False)
    for dev in _DEV_NODES:
        if os.path.exists(dev):
            allow_path(dev, _FS_WRITE_FILE, required=False)

    if int(libc.prctl(ctypes.c_int(_PR_SET_NO_NEW_PRIVS), ctypes.c_ulong(1), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0))) != 0:
        _fail("no_new_privs_failed", f"prctl(NO_NEW_PRIVS) errno={ctypes.get_errno()}")
    if int(libc.syscall(ctypes.c_long(_NR_RESTRICT_SELF), ctypes.c_int(rs_fd), ctypes.c_uint(0))) != 0:
        _fail("restrict_self_failed", f"landlock_restrict_self errno={ctypes.get_errno()}")
    os.close(rs_fd)
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
'''

_STORE = f"""set -e
{_KEY}
d={_CACHE}
mkdir -p "$d"
cat > "$d/.fx.part"
printf '%s  %s\\n' "$1" "$d/.fx.part" | sha256sum -c --status
chmod 755 "$d/.fx.part"
mv -f "$d/.fx.part" "$d/fx"
printf '%s\\n' "$d/fx"
"""


@dataclass(frozen=True)
class WslFxProbe:
    distro: str = ""
    binary: str = ""
    version: str = ""
    git_version: str = ""
    platform_key: str = ""
    fence: str = ""
    fence_bin: str = ""
    reason: str = ""
    message: str = ""
    detail: str = ""
    fix: str = ""

    @property
    def available(self) -> bool:
        return (
            not self.reason
            and bool(self.binary)
            and self.fence in ("landlock", "bwrap")
            and git_ops.git_version_meets_minimum(self.git_version)
        )

    @property
    def route(self) -> str:
        return f"wsl:{self.distro}" if self.distro else "wsl"


def configured_wsl_distro(explicit: str = "") -> str:
    return (
        explicit.strip()
        or os.environ.get("CLIO_CODER_WSL_DISTRO", "").strip()
        or os.environ.get("CLIO_ACP_WSL_DISTRO", "").strip()
    )


def select_wsl_distro(explicit: str = "", *, wsl: str | None = None) -> str:
    """Resolve the target WSL2 distro, preferring CLIO's pinned ``clio-coder`` distro when present."""
    configured = configured_wsl_distro(explicit)
    if configured:
        return configured
    exe = wsl or wsl_executable()
    if exe is None:
        return ""
    versions = _wsl_distro_versions(exe)
    if versions.get(DEFAULT_WSL_DISTRO.lower()) == 2:
        return DEFAULT_WSL_DISTRO
    return ""


def wsl_executable() -> str | None:
    if system_root := os.environ.get("SystemRoot") or os.environ.get("WINDIR"):
        executable = Path(system_root) / "System32" / "wsl.exe"
        if executable.is_file():
            return str(executable)
    return shutil.which("wsl.exe")


def provision_command(distro: str) -> str:
    suffix = f" {distro}" if distro else ""
    return f'"{sys.executable}" -m clio_coder.fx_packaging --wsl{suffix}'


def provision_distro_command(distro: str = DEFAULT_WSL_DISTRO) -> str:
    return f'"{sys.executable}" -m clio_coder.fx_packaging --wsl-import <DIR> --distro {distro}'


def _detect_host_linux_platform_key() -> str:
    arch = std_platform.machine().strip().lower()
    if arch in ("amd64", "x86_64", "x64"):
        return "linux-x86_64"
    if arch in ("arm64", "aarch64"):
        return "linux-arm64"
    return ""


_PROBE_LOCK = threading.Lock()
_PROBE_SHUTDOWN = False
_ACTIVE_PROBE_PROCS: set[subprocess.Popen[bytes]] = set()
_PROBE_REAP_TIMEOUT_S = 2.0
_EXIT_RACE_WAIT_S = 0.1
_PIPE_DRAIN_TIMEOUT_S = 0.05
_PIPE_THREAD_ATTRS: tuple[tuple[str, str], ...] = (
    ("stdin", "_stdin_thread"),
    ("stdout", "stdout_thread"),
    ("stderr", "stderr_thread"),
)


def _close_probe_pipes(
    proc: subprocess.Popen[bytes], *, drain_timeout_s: float | None = None
) -> None:
    """Close probe pipes without blocking on live Popen reader/writer threads.

    On Windows, Popen.communicate() leaves daemon reader/writer threads holding
    BufferedReader/BufferedWriter stream locks after a timeout. Closing a stream
    while its thread is blocked in ReadFile/WriteFile stalls until the remote
    pipe end closes (child or grandchild exit).
    """
    budget_s = _PIPE_DRAIN_TIMEOUT_S if drain_timeout_s is None else drain_timeout_s
    deadline = time.monotonic() + max(0.0, budget_s)
    still_open: list[str] = []
    for stream_attr, thread_attr in _PIPE_THREAD_ATTRS:
        stream = getattr(proc, stream_attr, None)
        if stream is None or getattr(stream, "closed", False):
            continue
        thread = getattr(proc, thread_attr, None)
        if isinstance(thread, threading.Thread) and thread.is_alive():
            remaining = deadline - time.monotonic()
            if remaining > 0:
                thread.join(timeout=remaining)
            if thread.is_alive():
                still_open.append(stream_attr)
                continue
        with contextlib.suppress(OSError, ValueError):
            stream.close()
    if still_open and proc.poll() is not None:
        logger.warning(
            "WSL probe process (pid=%s) exited but %s pipe thread(s) remain active "
            "(likely inherited handles); leaving daemon thread(s) to close on EOF.",
            getattr(proc, "pid", None),
            ", ".join(still_open),
        )


def _reap_probe_process(
    proc: subprocess.Popen[bytes], *, reap_timeout_s: float | None = None
) -> None:
    """Terminate and boundedly reap a WSL probe subprocess, surfacing live kill failures."""
    timeout_s = _PROBE_REAP_TIMEOUT_S if reap_timeout_s is None else reap_timeout_s
    if proc.poll() is not None:
        _close_probe_pipes(proc)
        return
    try:
        proc.kill()
    except OSError as exc:
        if proc.poll() is None:
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                proc.wait(timeout=_EXIT_RACE_WAIT_S)
        exited = proc.poll() is not None
        _close_probe_pipes(proc, drain_timeout_s=None if exited else 0.0)
        if exited:
            return
        raise CoderError(
            f"Could not terminate WSL probe process (pid={getattr(proc, 'pid', None)}): {exc}",
            reason="wsl_probe_kill_failed",
        ) from exc
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        exited = proc.poll() is not None
        _close_probe_pipes(proc, drain_timeout_s=None if exited else 0.0)
        if not exited:
            raise CoderError(
                f"WSL probe process (pid={getattr(proc, 'pid', None)}) did not exit after kill.",
                reason="wsl_probe_kill_failed",
            ) from exc
        return
    except OSError as exc:
        exited = proc.poll() is not None
        _close_probe_pipes(proc, drain_timeout_s=None if exited else 0.0)
        if not exited:
            raise CoderError(
                f"WSL probe process (pid={getattr(proc, 'pid', None)}) could not be reaped after kill: {exc}",
                reason="wsl_probe_kill_failed",
            ) from exc
        return
    _close_probe_pipes(proc)


def reset_probe_shutdown() -> None:
    """Allow read-only WSL availability probes for a fresh lifecycle."""
    global _PROBE_SHUTDOWN
    with _PROBE_LOCK:
        _PROBE_SHUTDOWN = False


def cancel_active_probes() -> int:
    """Terminate in-flight read-only WSL availability probe subprocesses."""
    global _PROBE_SHUTDOWN
    with _PROBE_LOCK:
        _PROBE_SHUTDOWN = True
        procs = list(_ACTIVE_PROBE_PROCS)
    cancelled = 0
    for proc in procs:
        if proc.poll() is not None:
            continue
        try:
            proc.kill()
        except OSError as exc:
            if proc.poll() is not None:
                continue
            logger.warning(
                "Failed to terminate WSL probe process (pid=%s): %s",
                getattr(proc, "pid", None),
                exc,
            )
            continue
        cancelled += 1
    return cancelled


def _run(
    argv: list[str],
    data: bytes | None = None,
    *,
    timeout_s: float = _PROBE_TIMEOUT_S,
    cancellable: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    env = {**os.environ, "WSL_UTF8": "1"}
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if not cancellable:
        return subprocess.run(
            argv,
            input=data,
            capture_output=True,
            timeout=timeout_s,
            env=env,
            creationflags=creationflags,
            check=False,
        )
    with _PROBE_LOCK:
        if _PROBE_SHUTDOWN:
            raise CoderError("Server is shutting down.", reason="server_shutting_down")
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        creationflags=creationflags,
    )
    aborted_at_launch = False
    with _PROBE_LOCK:
        if _PROBE_SHUTDOWN:
            aborted_at_launch = True
        else:
            _ACTIVE_PROBE_PROCS.add(proc)
    if aborted_at_launch:
        _reap_probe_process(proc)
        raise CoderError("Server is shutting down.", reason="server_shutting_down")
    try:
        try:
            stdout, stderr = proc.communicate(input=data, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _reap_probe_process(proc)
            raise
        except BaseException:
            if proc.poll() is None:
                _reap_probe_process(proc)
            raise
    finally:
        with _PROBE_LOCK:
            _ACTIVE_PROBE_PROCS.discard(proc)
    with _PROBE_LOCK:
        shutting_down = _PROBE_SHUTDOWN
    if shutting_down:
        raise CoderError("Server is shutting down.", reason="server_shutting_down")
    return subprocess.CompletedProcess(
        argv,
        proc.returncode if proc.returncode is not None else -1,
        stdout or b"",
        stderr or b"",
    )


def build_wsl_probe_argv(wsl: str, distro: str = "") -> list[str]:
    """Build the exact argv used to probe a WSL2 distro (no nested Python quotes)."""
    return [
        wsl,
        *(["-d", distro] if distro else []),
        "-e",
        "sh",
        "-c",
        _PROBE,
        "sh",
        _LANDLOCK_PROBE_B64,
    ]


def wsl_git_version(distro: str = "") -> str:
    """Return ``git --version`` output from inside the target WSL2 distro (or empty string)."""
    wsl = wsl_executable()
    if wsl is None:
        return ""
    target = select_wsl_distro(distro, wsl=wsl)
    try:
        proc = _run([wsl, *(["-d", target] if target else []), "-e", "git", "--version"])
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0:
        return ""
    return _text(proc.stdout).splitlines()[0] if _text(proc.stdout) else ""


def _wsl(
    wsl: str, distro: str, script: str, *args: str, data: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    return _run(
        [wsl, *(["-d", distro] if distro else []), "-e", "sh", "-c", script, "sh", *args],
        data,
    )


def _text(raw: bytes) -> str:
    """Decode wsl.exe output (UTF-16LE for control commands, UTF-8 for guest stdout)."""
    if not raw:
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace").strip()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace").strip()
    if b"\x00" in raw and len(raw) >= 2:
        # wsl.exe -l emits UTF-16LE even without a BOM on some builds.
        odd_nuls = sum(1 for i in range(1, len(raw), 2) if raw[i] == 0)
        if odd_nuls >= len(raw) // 4:
            trimmed = raw[:-1] if len(raw) % 2 else raw
            return trimmed.decode("utf-16-le", errors="replace").strip()
    return raw.decode("utf-8", errors="replace").strip()


def wsl_error_code(*streams: bytes) -> str:
    """Extract a Windows control error, not localized text or guest output."""
    for raw in streams:
        if match := re.search(r"\bWsl/[A-Za-z0-9_/.-]{1,128}", _text(raw)):
            return match.group().rstrip(".")
    return ""


def _parse_wsl_distro_versions(output: str) -> dict[str, int]:
    versions: dict[str, int] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _WSL_LIST_VERBOSE_RE.match(line)
        if match is None:
            continue
        versions[match.group("name").strip().lower()] = int(match.group("version"))
    return versions


def _wsl_distro_versions_strict(
    wsl: str, *, timeout_s: float = _PROBE_TIMEOUT_S, cancellable: bool = False
) -> dict[str, int]:
    """Read distro VERSIONs from ``wsl.exe -l -v``, raising ``CoderError`` if listing fails."""
    try:
        proc = _run([wsl, "-l", "-v"], timeout_s=timeout_s, cancellable=cancellable)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CoderError(
            f"wsl.exe -l -v failed while inspecting WSL distros: {exc}",
            reason=WSL_PROBE_FAILED,
        ) from exc
    out = _text(proc.stdout)
    err = _text(proc.stderr)
    combined = f"{out}\n{err}".strip()
    if proc.returncode != 0:
        if "no installed distributions" in combined.lower():
            return {}
        raise CoderError(
            f"wsl.exe -l -v exited {proc.returncode}: {combined or 'unknown error'}",
            reason=WSL_PROBE_FAILED,
        )
    return _parse_wsl_distro_versions(out)


def _wsl_distro_versions(wsl: str) -> dict[str, int]:
    """Read authoritative distro VERSION (1 or 2) from ``wsl.exe -l -v``."""
    try:
        return _wsl_distro_versions_strict(wsl, cancellable=True)
    except CoderError as exc:
        if exc.reason == "server_shutting_down":
            raise
        return {}


def _missing(
    reason: str,
    message: str,
    detail: str,
    fix: str,
    *,
    distro: str = "",
    key: str = "",
) -> WslFxProbe:
    return WslFxProbe(
        distro=distro,
        platform_key=key,
        reason=reason,
        message=message,
        detail=detail,
        fix=fix,
    )


def probe_wsl_fx(distro: str = "") -> WslFxProbe:
    """Verify the guest engine, its supervisor and the write fence."""
    wsl = wsl_executable()
    if wsl is None:
        return _missing(WSL_UNAVAILABLE, "Needs WSL", "wsl.exe was not found.", "wsl --install")
    target = select_wsl_distro(distro, wsl=wsl)
    try:
        proc = _run(build_wsl_probe_argv(wsl, target), cancellable=True)
    except OSError as exc:
        return _missing(
            WSL_UNAVAILABLE,
            "Needs WSL",
            f"wsl.exe failed to start: {exc}",
            "wsl --install",
        )
    except subprocess.TimeoutExpired as exc:
        return _missing(
            WSL_PROBE_FAILED,
            "Needs WSL",
            f"WSL did not answer within {exc.timeout:g}s.",
            "wsl --shutdown",
            distro=target,
        )

    fields = dict(line.split("=", 1) for line in _text(proc.stdout).splitlines() if "=" in line)
    if proc.returncode != 0 or not fields.get("distro"):
        if wsl_error_code(proc.stdout, proc.stderr) == "Wsl/E_ACCESSDENIED":
            return _missing(
                "wsl_access_denied",
                "Windows denied access to WSL2 (Wsl/E_ACCESSDENIED).",
                "Wsl/E_ACCESSDENIED",
                "Check that the launching Windows account can use the selected WSL2 distribution.",
                distro=target,
            )
        failure = _text(proc.stderr) or f"exit {proc.returncode}"
        try:
            listed = _run([wsl, "-l", "-q"], cancellable=True)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return _missing(WSL_UNAVAILABLE, "Needs WSL", f"wsl.exe failed: {exc}", "wsl --install")
        if listed.returncode != 0:
            return _missing(
                WSL_UNAVAILABLE,
                "Needs WSL",
                f"WSL is not ready: {_text(listed.stderr or listed.stdout)}",
                "wsl --install",
            )
        names = [line.strip() for line in _text(listed.stdout).splitlines() if line.strip()]
        if not names:
            return _missing(
                WSL_DISTRO_MISSING,
                "Needs a WSL2 distro",
                "No WSL2 distro is installed.",
                f"wsl --install -d {target}" if target else "wsl --install",
            )
        if target and target.lower() not in (n.lower() for n in names):
            return _missing(
                WSL_DISTRO_MISSING,
                "Needs a WSL2 distro",
                f"WSL distro {target!r} is not installed (installed: {', '.join(names)}).",
                f"wsl --install -d {target}",
                distro=target,
            )
        return _missing(
            WSL_PROBE_FAILED,
            "Needs a WSL2 distro",
            f"WSL probe failed: {failure}",
            "wsl --shutdown",
            distro=target,
        )

    name = fields["distro"].strip()
    key = fields.get("key", "").strip()
    binary = fields.get("fx", "").strip()

    versions = _wsl_distro_versions(wsl)
    wsl_ver = versions.get(name.lower())
    if wsl_ver != 2:
        detail = (
            f"Distro {name!r} is running WSL{wsl_ver} (VERSION {wsl_ver} in wsl -l -v)."
            if wsl_ver is not None
            else f"Could not verify WSL2 VERSION for distro {name!r} from wsl -l -v."
        )
        return _missing(
            WSL_DISTRO_MISSING,
            "Needs a WSL2 distro",
            detail,
            f"wsl --set-version {name} 2",
            distro=name,
            key=key,
        )

    guest_git = fields.get("git_version", "").strip()
    min_label = git_ops.min_relative_worktree_git_label()
    if not git_ops.git_version_meets_minimum(guest_git):
        found_label = git_ops.format_git_version_found(guest_git)
        return _missing(
            WSL_GIT_UNSUPPORTED,
            f"Needs Git {min_label} or newer in {name} (found {found_label})",
            (
                f"WSL2 distro {name!r} has Git {guest_git or 'missing'}, but clio-coder requires "
                f"Git >= {min_label} for relative linked worktrees without upgrading repository "
                f"format. Import CLIO's pinned Ubuntu {WSL_ROOTFS_VERSION} LTS WSL2 distro or "
                f"upgrade Git in {name!r}."
            ),
            provision_distro_command(),
            distro=name,
            key=key,
        )

    asset = FX_RELEASE_MANIFEST.get(key)
    if not binary:
        return _missing(
            FX_MISSING,
            f"Needs pinned fx in {name}",
            f"Pinned fx v{FX_RELEASE_VERSION} is not installed in WSL2 distro {name!r}.",
            provision_command(name),
            distro=name,
            key=key,
        )

    if asset is None or fields.get("sha", "").strip().lower() != asset.binary_sha256:
        return _missing(
            FX_CHECKSUM,
            f"Needs pinned fx in {name}",
            f"Cached fx in {name!r} does not match pinned v{FX_RELEASE_VERSION} SHA-256.",
            provision_command(name),
            distro=name,
            key=key,
        )

    fence = fields.get("fence", "").strip().lower()
    fence_bin = fields.get("fence_bin", "").strip()
    if fence == "missing_python":
        return _missing(
            WSL_PYTHON_MISSING,
            f"Needs Python 3 in {name}",
            "The coding supervisor requires /usr/bin/python3 even with bubblewrap.",
            "Install the python3 package in the WSL2 distro.",
            distro=name,
            key=key,
        )
    if fence not in ("landlock", "bwrap"):
        return _missing(
            WSL_CONFINEMENT_UNAVAILABLE,
            "Needs WSL2 write confinement",
            (
                f"WSL2 distro {name!r} has neither enforceable Landlock (with python3) "
                "nor working bubblewrap (bwrap) to confine clio-coder writes."
            ),
            _CONFINEMENT_FIX,
            distro=name,
            key=key,
        )

    return WslFxProbe(
        distro=name,
        binary=binary,
        version=fields.get("version", "").strip(),
        git_version=fields.get("git_version", "").strip(),
        platform_key=key,
        fence=fence,
        fence_bin=fence_bin,
    )


def provision_wsl_fx(distro: str = "") -> str:
    """Download the verified pinned Linux ``fx`` binary and install it inside WSL2."""
    probe = probe_wsl_fx(distro)
    if probe.reason not in ("", FX_MISSING, FX_CHECKSUM):
        raise CoderError(probe.detail or probe.message, reason=probe.reason, fix=probe.fix)
    if probe.platform_key not in FX_RELEASE_MANIFEST:
        raise CoderError(
            f"fx {FX_RELEASE_VERSION} has no Linux build for {probe.distro}'s CPU ({probe.platform_key})",
            reason=UNAVAILABLE_FOR_PLATFORM,
            distro=probe.distro,
        )
    asset = FX_RELEASE_MANIFEST[probe.platform_key]
    scratch_base = Path(os.environ.get("CLIO_CODER_SCRATCH_DIR") or tempfile.gettempdir())
    scratch_base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch_base, prefix="clio-fx-wsl.") as scratch:
        data = install_verified_fx_binary(
            Path(scratch), platform_key=probe.platform_key
        ).read_bytes()
    wsl = wsl_executable()
    assert wsl is not None
    proc = _wsl(wsl, probe.distro, _STORE, asset.binary_sha256, data=data)
    if proc.returncode != 0:
        err = _text(proc.stderr) or f"exit {proc.returncode}"
        raise CoderError(
            f"Storing fx in WSL distro {probe.distro} failed: {err}",
            reason="fx_wsl_store_failed",
            distro=probe.distro,
        )
    return _text(proc.stdout).splitlines()[-1]


_LXSS_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Lxss"
_ERROR_NO_MORE_ITEMS = 259


def _normalize_windows_fs_path(raw: str) -> str:
    """Normalize a Windows path (including ``\\\\?\\`` extended prefixes) for equality checks."""
    text = raw.strip()
    if not text:
        return ""
    if text.startswith("\\\\?\\UNC\\"):
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\"):
        text = text[4:]
    elif text.startswith("//?/UNC/"):
        text = "//" + text[8:]
    elif text.startswith("//?/"):
        text = text[4:]
    try:
        resolved = str(Path(text).expanduser().resolve())
    except OSError:
        resolved = os.path.normpath(text)
    if resolved.startswith("\\\\?\\UNC\\"):
        resolved = "\\\\" + resolved[8:]
    elif resolved.startswith("\\\\?\\"):
        resolved = resolved[4:]
    return os.path.normcase(os.path.normpath(resolved)).rstrip("\\/")


def _read_wsl_distro_base_path(distro: str) -> tuple[str | None, str]:
    """Read ``BasePath`` for ``distro`` from ``HKCU\\...\\Lxss``.

    Returns ``(base_path, error)``:
    - ``(str, "")`` when one matching Lxss entry has a non-empty ``BasePath``.
    - ``(None, "")`` when Lxss was read cleanly and ``distro`` is not registered.
    - ``(None, reason)`` when ownership cannot be determined reliably.
    """
    target = distro.strip().lower()
    if not target:
        return None, "empty distro name"
    if sys.platform != "win32":
        return None, "Lxss registry lookup is only available on Windows"
    import winreg  # noqa: PLC0415

    try:
        lxss_key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _LXSS_REG_PATH)
    except FileNotFoundError:
        return None, ""
    except OSError as exc:
        return None, f"failed to open HKCU\\{_LXSS_REG_PATH}: {exc}"

    matches: list[str] = []
    errors: list[str] = []
    with lxss_key:
        idx = 0
        while True:
            try:
                sub_name = winreg.EnumKey(lxss_key, idx)
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (None, _ERROR_NO_MORE_ITEMS):
                    errors.append(f"failed to enumerate HKCU\\{_LXSS_REG_PATH}: {exc}")
                break
            idx += 1
            try:
                with winreg.OpenKey(lxss_key, sub_name) as sub:
                    dist_name, _ = winreg.QueryValueEx(sub, "DistributionName")
                    if not isinstance(dist_name, str) or dist_name.strip().lower() != target:
                        continue
                    base_path, _ = winreg.QueryValueEx(sub, "BasePath")
                    if isinstance(base_path, str) and base_path.strip():
                        matches.append(base_path.strip())
                    else:
                        errors.append(f"Lxss entry {sub_name} for {distro!r} has empty BasePath")
            except FileNotFoundError:
                continue
            except OSError as exc:
                errors.append(f"failed to read Lxss subkey {sub_name}: {exc}")

    if len(matches) == 1 and not errors:
        return matches[0], ""
    if len(matches) > 1:
        return None, f"multiple Lxss entries found for {distro!r}"
    if errors:
        return None, "; ".join(errors)
    return None, ""


@contextmanager
def _wsl_import_lock(lock_path: Path, *, distro: str) -> Iterator[None]:
    """Acquire a non-blocking cross-process lock file around WSL check-and-import."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        if sys.platform == "win32":
            import msvcrt  # noqa: PLC0415

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"0")
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise CoderError(
                    f"Another WSL import for {distro!r} is already running (lock: {lock_path})",
                    reason="wsl_import_locked",
                    distro=distro,
                    lock_path=str(lock_path),
                ) from exc
            locked = True
        else:
            import fcntl  # noqa: PLC0415

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise CoderError(
                    f"Another WSL import for {distro!r} is already running (lock: {lock_path})",
                    reason="wsl_import_locked",
                    distro=distro,
                    lock_path=str(lock_path),
                ) from exc
            locked = True
        yield
    finally:
        if locked:
            try:
                if sys.platform == "win32":
                    import msvcrt  # noqa: PLC0415

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl  # noqa: PLC0415

                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError as exc:
                logger.warning("wsl_import_lock_release_failed path=%s error=%s", lock_path, exc)
        os.close(fd)
        if sys.platform == "win32":
            # Windows refuses to unlink files held open by another process, so cleanup is race-free.
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass


def _select_rootfs_scratch_parent(dest_dir: Path) -> Path:
    """Choose a parent directory outside ``dest_dir`` for this run's owned download temp dir."""
    env_scratch = os.environ.get("CLIO_CODER_SCRATCH_DIR", "").strip()
    if env_scratch:
        candidate = Path(env_scratch).expanduser().resolve()
        if candidate != dest_dir and dest_dir not in candidate.parents:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
    parent = dest_dir.parent
    if parent != dest_dir:
        parent.mkdir(parents=True, exist_ok=True)
        return parent
    fallback = Path(tempfile.gettempdir()).resolve()
    if fallback == dest_dir or dest_dir in fallback.parents:
        raise CoderError(
            f"Cannot allocate temporary download directory outside {dest_dir}",
            reason="wsl_rootfs_scratch_unavailable",
            install_dir=str(dest_dir),
        )
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _download_verified_rootfs(
    asset: WslRootfsAsset,
    scratch_dir: Path,
    *,
    timeout_s: float = 300.0,
) -> Path:
    """Download and SHA-256-verify ``asset`` inside a run-owned ``scratch_dir``."""
    req = urllib.request.Request(asset.url, headers={"User-Agent": "clio-coder/1"})
    part = scratch_dir / "rootfs.tar.gz.part"
    dest = scratch_dir / "rootfs.tar.gz"
    context = tls_context()
    with (
        urllib.request.urlopen(req, timeout=timeout_s, context=context) as resp,
        part.open("wb") as out,
    ):  # noqa: S310
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    if not verify_file_sha256(part, asset.sha256):
        raise CoderError(
            f"Downloaded rootfs SHA-256 mismatch for {asset.distro_label}",
            reason="wsl_rootfs_checksum_mismatch",
            url=asset.url,
            expected=asset.sha256,
        )
    os.replace(part, dest)
    return dest


def _remove_owned_scratch_dir(scratch_dir: Path | None) -> str:
    """Delete ``scratch_dir`` and return an error message if anything remains."""
    if scratch_dir is None or not scratch_dir.exists():
        return ""
    try:
        shutil.rmtree(scratch_dir)
    except OSError as exc:
        return f"temporary download directory still present at {scratch_dir}: {exc}"
    if scratch_dir.exists():
        return f"temporary download directory still present at {scratch_dir}"
    return ""


def _wsl_import_lock_path(target_distro: str) -> Path:
    """Return a stable per-user, per-distro lock path independent of scratch or install dirs."""
    safe_distro = re.sub(r"[^A-Za-z0-9._-]+", "_", target_distro.lower()).strip("._") or "distro"
    if sys.platform == "win32":
        base = (
            os.environ.get("CLIO_RUNTIME_STATE_DIR", "").strip()
            or os.environ.get("LOCALAPPDATA", "").strip()
            or str(Path.home() / "AppData" / "Local")
        )
    else:
        base = (
            os.environ.get("CLIO_RUNTIME_STATE_DIR", "").strip()
            or os.environ.get("XDG_STATE_HOME", "").strip()
            or str(Path.home() / ".local" / "state")
        )
    return (
        Path(base).expanduser().resolve()
        / "clio-coder"
        / "locks"
        / f"wsl-import-{safe_distro}.lock"
    )


def provision_wsl_distro(
    install_dir: Path | str,
    *,
    distro: str = DEFAULT_WSL_DISTRO,
    platform_key: str | None = None,
    rootfs_archive: Path | str | None = None,
    timeout_s: float = 300.0,
) -> WslFxProbe:
    """Import CLIO's pinned Ubuntu 26.04.1 LTS WSL2 distro into ``install_dir``, bootstrap Git >= 2.48 via apt, and install pinned ``fx``."""
    wsl = wsl_executable()
    if wsl is None:
        raise CoderError("wsl.exe was not found", reason=WSL_UNAVAILABLE, fix="wsl --install")
    target_distro = distro.strip() or DEFAULT_WSL_DISTRO
    key = (platform_key or _detect_host_linux_platform_key()).strip()
    asset = WSL_ROOTFS_MANIFEST.get(key)
    if asset is None:
        raise CoderError(
            f"No pinned WSL2 rootfs asset for architecture {key or std_platform.machine()!r}",
            reason=UNAVAILABLE_FOR_PLATFORM,
            platform_key=key,
        )
    dest_dir = Path(install_dir).expanduser().resolve()
    scratch_parent = _select_rootfs_scratch_parent(dest_dir)
    lock_path = _wsl_import_lock_path(target_distro)

    with _wsl_import_lock(lock_path, distro=target_distro):
        return _provision_wsl_distro_locked(
            wsl=wsl,
            dest_dir=dest_dir,
            scratch_parent=scratch_parent,
            target_distro=target_distro,
            asset=asset,
            rootfs_archive=rootfs_archive,
            timeout_s=timeout_s,
        )


def _reconcile_failed_wsl_import(
    *,
    wsl: str,
    target_distro: str,
    dest_dir: Path,
    import_succeeded: bool,
) -> tuple[list[str], dict[str, Any]]:
    """Verify ownership via Lxss ``BasePath``; only unregister a confirmed post-import failure."""
    rollback_errors: list[str] = []
    meta: dict[str, Any] = {}
    expected_norm = _normalize_windows_fs_path(str(dest_dir))

    listed: bool | None
    list_error = ""
    try:
        current_versions = _wsl_distro_versions_strict(wsl, timeout_s=30.0)
        listed = target_distro.lower() in current_versions
    except CoderError as exc:
        listed = None
        list_error = str(exc)

    reg_base_path, reg_error = _read_wsl_distro_base_path(target_distro)
    reg_norm = _normalize_windows_fs_path(reg_base_path) if reg_base_path else ""
    matches_dest = bool(reg_norm) and reg_norm == expected_norm

    if import_succeeded and matches_dest:
        meta["ownership_verified"] = True
        try:
            unreg = _run([wsl, "--unregister", target_distro], timeout_s=60.0)
            if unreg.returncode != 0:
                unreg_err = _text(unreg.stderr or unreg.stdout) or f"exit {unreg.returncode}"
                rollback_errors.append(
                    f"wsl --unregister {target_distro!r} failed (rc={unreg.returncode}): {unreg_err}"
                )
        except (OSError, subprocess.TimeoutExpired) as unreg_exc:
            rollback_errors.append(f"wsl --unregister {target_distro!r} failed: {unreg_exc}")

        still_listed: bool | None
        try:
            post_versions = _wsl_distro_versions_strict(wsl, timeout_s=30.0)
            still_listed = target_distro.lower() in post_versions
        except CoderError as check_exc:
            still_listed = None
            rollback_errors.append(
                f"could not verify WSL distro removal for {target_distro!r}: {check_exc}"
            )
        post_base, post_reg_err = _read_wsl_distro_base_path(target_distro)
        if post_reg_err:
            rollback_errors.append(
                f"could not verify Lxss removal for {target_distro!r}: {post_reg_err}"
            )
        if still_listed is True or (
            post_base is not None and _normalize_windows_fs_path(post_base) == expected_norm
        ):
            meta["registration_status"] = "still_registered"
            meta["leftover_distro"] = target_distro
            if not rollback_errors:
                rollback_errors.append(
                    f"WSL distro {target_distro!r} is still registered after rollback"
                )
        elif still_listed is None or post_reg_err:
            meta["registration_status"] = "unverified"
            meta["leftover_distro"] = target_distro
        else:
            meta["registration_status"] = "unregistered"
    elif not import_succeeded and matches_dest:
        # Never unregister after a failed or timed-out import: another caller targeting the same
        # name and directory may own the registration. Leave it intact and report unverified.
        meta["ownership_verified"] = False
        meta["registration_status"] = "unverified"
        meta["leftover_distro"] = target_distro
        meta["registered_base_path"] = reg_base_path
        if dest_dir.exists():
            meta["leftover_install_path"] = str(dest_dir)
        rollback_errors.append(
            f"left WSL distro {target_distro!r} untouched after unsuccessful import because "
            f"creation ownership cannot be confirmed for {dest_dir} "
            f"(registered BasePath: {reg_base_path})"
        )
    elif reg_base_path is not None:
        # Positive proof that the registered distro belongs to a different BasePath: never unregister!
        meta["ownership_verified"] = False
        meta["registration_status"] = "owned_elsewhere"
        meta["registered_base_path"] = reg_base_path
        if import_succeeded:
            meta["leftover_distro"] = target_distro
            rollback_errors.append(
                f"refused to unregister {target_distro!r} because Lxss BasePath "
                f"({reg_base_path}) does not match install_dir ({dest_dir})"
            )
    elif listed is False and not reg_error:
        meta["registration_status"] = "not_registered"
    else:
        # Uncertain registration or ownership: never unregister blindly; report distro and path.
        meta["ownership_verified"] = False
        meta["registration_status"] = "unverified"
        meta["leftover_distro"] = target_distro
        if dest_dir.exists():
            meta["leftover_install_path"] = str(dest_dir)
        reasons = [part for part in (list_error, reg_error) if part]
        if listed is True and not reasons:
            reasons.append(
                f"distro {target_distro!r} is listed by wsl -l -v without a verifiable Lxss BasePath"
            )
        detail = "; ".join(reasons) if reasons else "registration state could not be confirmed"
        rollback_errors.append(
            f"left WSL distro {target_distro!r} untouched because ownership could not be verified "
            f"for {dest_dir}: {detail}"
        )

    vhdx_path = dest_dir / "ext4.vhdx"
    if vhdx_path.exists():
        meta["leftover_install_path"] = str(dest_dir)
        rollback_errors.append(f"install disk still present at {vhdx_path}")
    elif meta.get("leftover_distro") and dest_dir.exists():
        meta["leftover_install_path"] = str(dest_dir)

    return rollback_errors, meta


def _provision_wsl_distro_locked(
    *,
    wsl: str,
    dest_dir: Path,
    scratch_parent: Path,
    target_distro: str,
    asset: WslRootfsAsset,
    rootfs_archive: Path | str | None,
    timeout_s: float,
) -> WslFxProbe:
    versions = _wsl_distro_versions_strict(wsl)
    if target_distro.lower() in versions:
        raise CoderError(
            f"WSL distro {target_distro!r} is already registered; unregister it first or choose a new --distro name.",
            reason="wsl_distro_already_exists",
            distro=target_distro,
        )
    dest_dir_created_by_run = not dest_dir.exists()
    dest_dir.mkdir(parents=True, exist_ok=True)

    scratch_dir: Path | None = None
    import_attempted = False
    import_succeeded = False
    try:
        if rootfs_archive is not None:
            archive_path = Path(rootfs_archive).expanduser().resolve()
            if not archive_path.is_file():
                raise CoderError(
                    f"Rootfs archive not found: {archive_path}",
                    reason="wsl_rootfs_missing",
                    path=str(archive_path),
                )
            if not verify_file_sha256(archive_path, asset.sha256):
                raise CoderError(
                    f"Rootfs archive SHA-256 mismatch for {asset.distro_label}",
                    reason="wsl_rootfs_checksum_mismatch",
                    path=str(archive_path),
                    expected=asset.sha256,
                )
        else:
            scratch_dir = Path(
                tempfile.mkdtemp(dir=scratch_parent, prefix=".clio-wsl-rootfs.")
            ).resolve()
            archive_path = _download_verified_rootfs(asset, scratch_dir, timeout_s=timeout_s)

        # Re-check immediately before --import in case another installer outside this parent won.
        pre_import_versions = _wsl_distro_versions_strict(wsl)
        if target_distro.lower() in pre_import_versions:
            raise CoderError(
                f"WSL distro {target_distro!r} was registered concurrently; refusing to overwrite or unregister it.",
                reason="wsl_distro_already_exists",
                distro=target_distro,
                install_dir=str(dest_dir),
            )

        import_attempted = True
        try:
            imp = _run(
                [
                    wsl,
                    "--import",
                    target_distro,
                    str(dest_dir),
                    str(archive_path),
                    "--version",
                    "2",
                ],
                timeout_s=timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise CoderError(
                f"wsl --import timed out after {timeout_s}s for {target_distro!r}",
                reason="wsl_import_timeout",
                distro=target_distro,
                install_dir=str(dest_dir),
            ) from exc
        if imp.returncode != 0:
            err = _text(imp.stderr or imp.stdout) or f"exit {imp.returncode}"
            raise CoderError(
                f"wsl --import failed for {target_distro!r}: {err}",
                reason="wsl_import_failed",
                distro=target_distro,
                install_dir=str(dest_dir),
            )
        import_succeeded = True

        # Archive is no longer needed once wsl --import finishes; remove our owned scratch now.
        early_scratch_err = _remove_owned_scratch_dir(scratch_dir)
        if not early_scratch_err:
            scratch_dir = None
        else:
            logger.warning("wsl_rootfs_scratch_cleanup_failed %s", early_scratch_err)

        try:
            boot = _run(
                [
                    wsl,
                    "-d",
                    target_distro,
                    "-u",
                    "root",
                    "-e",
                    "sh",
                    "-c",
                    _ROOTFS_BOOTSTRAP_SCRIPT,
                ],
                timeout_s=timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise CoderError(
                f"Bootstrapping git/python3 inside {target_distro!r} timed out after {timeout_s}s",
                reason="wsl_bootstrap_timeout",
                distro=target_distro,
                install_dir=str(dest_dir),
            ) from exc
        if boot.returncode != 0:
            err = _text(boot.stderr or boot.stdout) or f"exit {boot.returncode}"
            raise CoderError(
                f"Bootstrapping git/python3 inside {target_distro!r} failed: {err}",
                reason="wsl_bootstrap_failed",
                distro=target_distro,
                install_dir=str(dest_dir),
            )
        guest_git = wsl_git_version(target_distro)
        if not git_ops.git_version_meets_minimum(guest_git):
            min_label = git_ops.min_relative_worktree_git_label()
            raise CoderError(
                (
                    f"Provisioned WSL2 distro {target_distro!r} installed Git "
                    f"{guest_git or 'missing'}, below required {min_label}."
                ),
                reason=WSL_GIT_UNSUPPORTED,
                distro=target_distro,
                install_dir=str(dest_dir),
                wsl_git=guest_git,
                min_version=min_label,
            )
        provision_wsl_fx(target_distro)
        probe = probe_wsl_fx(target_distro)
        if not probe.available:
            raise CoderError(
                probe.detail
                or probe.message
                or f"Provisioned distro {target_distro!r} failed readiness probe",
                reason=probe.reason or WSL_PROBE_FAILED,
                fix=probe.fix,
                distro=target_distro,
                install_dir=str(dest_dir),
            )
        from clio_coder.guest_host import provision_peer

        provision_peer(target_distro, dest_dir)
        return probe
    except Exception as exc:
        rollback_errors: list[str] = []
        rollback_meta: dict[str, Any] = {}

        if import_attempted:
            rec_errors, rec_meta = _reconcile_failed_wsl_import(
                wsl=wsl,
                target_distro=target_distro,
                dest_dir=dest_dir,
                import_succeeded=import_succeeded,
            )
            rollback_errors.extend(rec_errors)
            rollback_meta.update(rec_meta)

        if (
            dest_dir_created_by_run
            and dest_dir.exists()
            and not rollback_meta.get("leftover_install_path")
        ):
            try:
                dest_dir.rmdir()
            except OSError as rm_exc:
                rollback_meta["leftover_install_path"] = str(dest_dir)
                rollback_errors.append(
                    f"created install directory still present at {dest_dir}: {rm_exc}"
                )

        scratch_err = _remove_owned_scratch_dir(scratch_dir)
        if scratch_err:
            rollback_meta["leftover_scratch_path"] = str(scratch_dir)
            rollback_errors.append(scratch_err)
        else:
            scratch_dir = None

        if rollback_errors or rollback_meta.get("registration_status") == "owned_elsewhere":
            base_details = dict(exc.details) if isinstance(exc, CoderError) else {}
            base_details.setdefault("distro", target_distro)
            base_details.setdefault("install_dir", str(dest_dir))
            base_details.update(rollback_meta)
            base_details["rollback_verified"] = not rollback_errors
            if rollback_errors:
                base_details["rollback_errors"] = rollback_errors

            notes: list[str] = list(rollback_errors)
            if rollback_meta.get("registration_status") == "owned_elsewhere":
                other_path = rollback_meta.get("registered_base_path", "")
                if not any("refused to unregister" in n for n in notes):
                    notes.append(
                        f"existing registration for {target_distro!r} at {other_path} left untouched"
                    )
            if rollback_meta.get("leftover_distro"):
                notes.append(f"remaining distro={rollback_meta['leftover_distro']}")
            if rollback_meta.get("leftover_install_path"):
                notes.append(f"remaining install_path={rollback_meta['leftover_install_path']}")
            if rollback_meta.get("leftover_scratch_path"):
                notes.append(f"remaining scratch_path={rollback_meta['leftover_scratch_path']}")
            if rollback_meta.get("registration_status") == "unverified":
                notes.append("registration_status=unverified")
            extra = "; ".join(notes)
            label = "rollback incomplete" if rollback_errors else "registration preserved"
            if isinstance(exc, CoderError):
                raise CoderError(
                    f"{exc} ({label}: {extra})",
                    reason=exc.reason,
                    fix=exc.fix,
                    details=base_details,
                ) from exc
            raise CoderError(
                f"{exc} ({label}: {extra})",
                reason="wsl_provision_failed",
                details=base_details,
            ) from exc
        raise
    finally:
        # Defensive cleanup if a non-Exception BaseException (e.g. KeyboardInterrupt) exits early.
        if scratch_dir is not None and scratch_dir.exists():
            final_err = _remove_owned_scratch_dir(scratch_dir)
            if final_err:
                logger.warning("wsl_rootfs_scratch_cleanup_failed %s", final_err)


def _decode_file_uri_path(uri: str) -> tuple[str, bool]:
    """Decode a ``file://`` URI to its raw local/UNC path, returning ``(path, is_file_uri)``."""
    if not uri.lower().startswith("file://"):
        return uri, False
    from urllib.parse import unquote, urlparse  # noqa: PLC0415

    parsed = urlparse(uri)
    decoded = unquote(parsed.path or "")
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return f"//{parsed.netloc}{decoded}", True
    # Windows file:///D:/foo -> D:/foo (must NOT remain /D:/foo which looks POSIX).
    if len(decoded) >= 3 and decoded[0] == "/" and decoded[2] == ":" and decoded[1].isalpha():
        return decoded[1:], True
    return decoded, True


def _encode_file_uri(path: str) -> str:
    """Encode a POSIX or Windows path back into a valid ``file://`` URI."""
    from urllib.parse import quote  # noqa: PLC0415

    if share := _WSL_SHARE_RE.match(path):
        distro_name = quote(share.group(1), safe="")
        rest = (share.group(2) or "").replace("\\", "/").lstrip("/")
        encoded_rest = quote(rest, safe="/")
        return (
            f"file://wsl.localhost/{distro_name}/{encoded_rest}"
            if encoded_rest
            else f"file://wsl.localhost/{distro_name}"
        )
    if _WINDOWS_DRIVE_RE.match(path):
        posix_win = path.replace("\\", "/")
        drive = posix_win[:2]
        rest = posix_win[2:]
        return f"file:///{drive}{quote(rest, safe='/')}"
    return f"file://{quote(path, safe='/')}"


def windows_to_wsl_path(raw_path: str, distro: str = "") -> str:
    """Map a Windows path or ``file://`` URI to WSL POSIX (preserving ``file://`` URIs)."""
    text = raw_path.strip()
    if not text:
        return ""
    body, is_uri = _decode_file_uri_path(text)
    if share := _WSL_SHARE_RE.match(body):
        if distro and share.group(1).lower() != distro.lower():
            raise CoderError(
                f"{raw_path!r} belongs to WSL distro {share.group(1)!r}, not {distro!r}",
                reason="wsl_path_other_distro",
                path=raw_path,
                distro=distro,
            )
        mapped = "/" + (share.group(2) or "").replace("\\", "/").strip("/")
        return _encode_file_uri(mapped) if is_uri else mapped
    if body.startswith("/"):
        return _encode_file_uri(body) if is_uri else body
    if body.startswith(("\\\\", "//")):
        raise CoderError(
            f"Unsupported UNC path for WSL2 transport: {raw_path!r}",
            reason="invalid_wsl_path",
            path=raw_path,
        )
    match = _WINDOWS_DRIVE_RE.match(body)
    if not match:
        raise CoderError(
            f"Cannot map path to WSL2: {raw_path!r}",
            reason="invalid_wsl_path",
            path=raw_path,
        )
    rest = (match.group(2) or "").replace("\\", "/").lstrip("/")
    drive = match.group(1).lower()
    mapped = f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"
    return _encode_file_uri(mapped) if is_uri else mapped


def wsl_to_windows_path(raw_path: str, distro: str = "") -> str:
    """Map a WSL POSIX path or ``file://`` URI back to its Windows path/URI."""
    text = raw_path.strip()
    if not text:
        return ""
    body, is_uri = _decode_file_uri_path(text)
    if _WINDOWS_DRIVE_RE.match(body) or _WSL_SHARE_RE.match(body):
        return _encode_file_uri(body) if is_uri else body
    if mnt := _WSL_MNT_RE.match(body):
        drive = mnt.group(1).upper()
        rest = (mnt.group(2) or "").replace("/", "\\").lstrip("\\")
        mapped = f"{drive}:\\{rest}" if rest else f"{drive}:\\"
        return _encode_file_uri(mapped) if is_uri else mapped
    if body.startswith("/") and distro:
        rel = body.lstrip("/").replace("/", "\\")
        mapped = f"\\\\wsl.localhost\\{distro}\\{rel}" if rel else f"\\\\wsl.localhost\\{distro}"
        return _encode_file_uri(mapped) if is_uri else mapped
    return text


@cache
def _distro_state_dir(distro: str) -> str:
    wsl = wsl_executable()
    if wsl is None:
        raise CoderError("wsl.exe is not available", reason=WSL_UNAVAILABLE)
    try:
        proc = _wsl(wsl, distro, 'printf "%s/clio-coder" "${XDG_STATE_HOME:-$HOME/.local/state}"')
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CoderError(f"wsl.exe failed: {exc}", reason=WSL_STATE_UNAVAILABLE) from exc
    state = _text(proc.stdout)
    if proc.returncode != 0 or not state.startswith("/"):
        err = _text(proc.stderr) or f"exit {proc.returncode}"
        raise CoderError(
            f"Cannot read state directory of WSL distro {distro}: {err}",
            reason=WSL_STATE_UNAVAILABLE,
            distro=distro,
        )
    return state


def wsl_session_home_paths(distro: str, session_id: str) -> tuple[Path, str]:
    """Return ``(windows_unc_path, wsl_posix_path)`` for a session's ``FX_HOME`` in WSL."""
    safe = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:20]
    state = _distro_state_dir(distro).rstrip("/")
    posix = f"{state}/sessions/{safe}"
    unc = Path(PureWindowsPath(f"//wsl.localhost/{distro}/").joinpath(*posix.strip("/").split("/")))
    return unc, posix


def remove_wsl_session_home(distro: str, session_id: str) -> bool:
    """Delete a session's per-session ``FX_HOME`` inside the given WSL2 distro, surfacing errors."""
    if not distro or not session_id:
        return False
    try:
        unc, posix = wsl_session_home_paths(distro, session_id)
    except CoderError as exc:
        raise CoderError(
            f"Failed to resolve WSL2 session home for cleanup in {distro!r}: {exc}",
            reason=WSL_CLEANUP_FAILED,
            distro=distro,
            session_id=session_id,
            cause=exc.reason,
        ) from exc
    if not unc.exists():
        return False
    try:
        shutil.rmtree(unc)
    except OSError as exc:
        raise CoderError(
            f"Failed to remove WSL2 session home {unc} ({posix}): {exc}",
            reason=WSL_CLEANUP_FAILED,
            distro=distro,
            session_id=session_id,
            path=str(unc),
            posix_path=posix,
        ) from exc
    if unc.exists():
        raise CoderError(
            f"WSL2 session home {unc} still exists after removal.",
            reason=WSL_CLEANUP_FAILED,
            distro=distro,
            session_id=session_id,
            path=str(unc),
            posix_path=posix,
        )
    return True


def build_wsl_confined_argv(
    fence: str,
    fence_bin: str,
    *,
    fx_home_unc: Path,
    fx_home_posix: str,
    write_roots: Sequence[str],
    target_argv: Sequence[str],
) -> list[str]:
    """Wrap ``target_argv`` in a guest-side Linux write fence (Landlock or bwrap)."""
    dedup_roots: list[str] = []
    for root in write_roots:
        cleaned = str(root or "").strip()
        if cleaned and cleaned not in dedup_roots:
            dedup_roots.append(cleaned)
    if not dedup_roots:
        raise CoderError(
            "WSL2 write confinement requires at least one writable root",
            reason=WSL_CONFINEMENT_UNAVAILABLE,
        )
    if fence == "landlock":
        fx_home_unc.mkdir(parents=True, exist_ok=True)
        shim_unc = fx_home_unc / _LANDLOCK_SHIM_NAME
        shim_unc.write_text(_LANDLOCK_SHIM_SOURCE, encoding="utf-8")
        shim_posix = f"{fx_home_posix.rstrip('/')}/{_LANDLOCK_SHIM_NAME}"
        return [fence_bin or "python3", shim_posix, *dedup_roots, "--", *target_argv]
    if fence == "bwrap":
        binds: list[str] = []
        for root in dedup_roots:
            binds.extend(["--bind", root, root])
        return [
            fence_bin or "bwrap",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--die-with-parent",
            *binds,
            "--",
            *target_argv,
        ]
    raise CoderError(
        f"Unsupported WSL2 confinement mechanism: {fence!r}",
        reason=WSL_CONFINEMENT_UNAVAILABLE,
    )
