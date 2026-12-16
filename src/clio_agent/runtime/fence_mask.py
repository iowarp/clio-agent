"""Hide private roots from a Landlock-fenced child (Linux).

Landlock rules only grant: the rung fences writes, but it cannot take a read of one subtree
out of a readable tree. Credential roots (``storage_access_roots`` denied roots: a storage
sign-in folder, an Obsidian Headless token) would stay readable to every fenced child, so
:func:`~clio_agent.runtime.storage_access.require_storage_fence` refused the rung whenever
one held a credential.

The :mod:`~clio_agent.runtime.landlock_exec` shim therefore takes leading ``--mask=<path>``
options. Before it applies Landlock it enters an unprivileged user and mount namespace of
its own (same uid and gid, no added privilege) and mounts an empty read-only tmpfs over each
masked directory, or a read-only bind of ``/dev/null`` over a masked file. Those mounts
cannot be undone by the child: ``execve`` with a nonzero uid drops the namespace's
capabilities, a nested namespace sees them locked, and Landlock refuses mount changes to a
restricted process.

Unprivileged user namespaces can be refused (AppArmor's
``kernel.apparmor_restrict_unprivileged_userns``, a container's seccomp profile). The rung
is accepted only after :func:`mask_support` has proven, in a real fenced child, that a masked
token cannot be read while the write root and a loopback port stay usable.

Import-light (``ctypes``/``os``): the shim imports it on every confined spawn.
"""

from __future__ import annotations

import ctypes
import os
import stat
from collections.abc import Sequence
from dataclasses import dataclass

#: A leading shim option naming a path the child must not see.
MASK_OPTION = "--mask="
#: Typed reason: this host cannot hide private roots from a Landlock-fenced child.
REASON_MASK_UNAVAILABLE = "credential_mask_unavailable"
#: What the person can do about it.
SETUP_STEP = (
    "Allow unprivileged user namespaces (`sysctl kernel.unprivileged_userns_clone=1`; on "
    "Ubuntu 23.10+ `sysctl kernel.apparmor_restrict_unprivileged_userns=0`; in a container, "
    "a seccomp profile that permits them), then retry."
)

_CLONE_NEWUSER = 0x10000000
_CLONE_NEWNS = 0x00020000
_MS_RDONLY = 0x1
_MS_NOSUID = 0x2
_MS_NODEV = 0x4
_MS_NOEXEC = 0x8
_MS_REMOUNT = 0x20
_MS_BIND = 0x1000
_MS_REC = 0x4000
_MS_PRIVATE = 0x40000
_SEALED = _MS_RDONLY | _MS_NOSUID | _MS_NODEV | _MS_NOEXEC


def split_masks(argv: list[str]) -> tuple[list[str], list[str]]:
    """Split leading ``--mask=<path>`` options from the rest of the shim's argv.

    Recognised only before any other argument, so a write root is never read as one.
    Raises ``ValueError`` on an empty or relative path.
    """
    masks: list[str] = []
    index = 0
    while index < len(argv) and argv[index].startswith(MASK_OPTION):
        path = argv[index][len(MASK_OPTION) :]
        if not os.path.isabs(path):
            raise ValueError(f"{MASK_OPTION} needs an absolute path, got {path!r}")
        masks.append(path)
        index += 1
    return masks, argv[index:]


def mask_options(paths: Sequence[os.PathLike[str] | str]) -> list[str]:
    """The shim options masking ``paths``."""
    return [f"{MASK_OPTION}{os.fspath(path)}" for path in paths]


def _write(path: str, value: str) -> None:
    with open(path, "w", encoding="ascii") as handle:
        handle.write(value)


def _mount(libc: ctypes.CDLL, source: str, target: str, fstype: str | None, flags: int) -> None:
    data = b"mode=0555,size=4k,nr_inodes=1" if fstype == "tmpfs" else None
    kind = fstype.encode() if fstype else None
    if libc.mount(source.encode(), target.encode(), kind, flags, data) != 0:
        raise OSError(ctypes.get_errno(), f"mount over {target} failed")


def apply_masks(paths: Sequence[str]) -> None:
    """Enter a private user and mount namespace and hide each of ``paths``.

    Must run single-threaded and before Landlock is applied. A path that no longer exists
    hides nothing. Raises ``OSError`` when the kernel refuses any step; the shim then exits
    without running the command.
    """
    if not paths:
        return
    libc = ctypes.CDLL(None, use_errno=True)
    uid, gid = os.getuid(), os.getgid()
    if libc.unshare(_CLONE_NEWUSER | _CLONE_NEWNS) != 0:
        raise OSError(ctypes.get_errno(), "unshare(user, mount) refused")
    _write("/proc/self/setgroups", "deny")
    _write("/proc/self/uid_map", f"{uid} {uid} 1")
    _write("/proc/self/gid_map", f"{gid} {gid} 1")
    if libc.mount(b"none", b"/", None, _MS_REC | _MS_PRIVATE, None) != 0:
        raise OSError(ctypes.get_errno(), "could not make the mount tree private")
    for path in paths:
        try:
            mode = os.stat(path).st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISDIR(mode):
            _mount(libc, "tmpfs", path, "tmpfs", _SEALED)
        else:
            _mount(libc, "/dev/null", path, None, _MS_BIND)
            _mount(libc, "none", path, None, _MS_BIND | _MS_REMOUNT | _SEALED)


@dataclass(frozen=True)
class MaskSupport:
    """Whether a Landlock-fenced child can be kept from reading a masked root."""

    available: bool
    detail: str = ""


_PROBE_CHILD = r"""
import ctypes, os, socket, sys
token, work, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
try:
    with open(token, encoding="utf-8") as handle:
        leaked = handle.read()
except OSError:
    leaked = ""
if leaked:
    sys.exit("the masked token was readable")
if ctypes.CDLL(None, use_errno=True).umount2(os.path.dirname(token).encode(), 2) == 0:
    sys.exit("the mask could be removed")
with open(os.path.join(work, "probe.txt"), "w", encoding="utf-8") as handle:
    handle.write("ok")
socket.create_connection(("127.0.0.1", port), timeout=5).close()
print("masked")
"""

_proven: MaskSupport | None = None


def mask_support() -> MaskSupport:
    """Prove, in a real Landlock-fenced child, that a masked token stays unreadable.

    The child must still write its write root and connect to a loopback port, as an ACP
    worker reaches the model proxy. Only a success is remembered, so a host fixed after a
    refusal is accepted on the next spawn without a restart.
    """
    global _proven  # noqa: PLW0603 - one proof per process
    if _proven is not None:
        return _proven
    result = _probe()
    if result.available:
        _proven = result
    return result


def _probe() -> MaskSupport:
    import socket  # noqa: PLC0415 - only the probe needs these
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415
    import tempfile  # noqa: PLC0415

    from clio_agent.runtime.sandbox_landlock import (  # noqa: PLC0415 - imports this module
        landlock_shim_prefix,
        probe_landlock,
    )

    if not sys.platform.startswith("linux"):
        return MaskSupport(False, "not Linux")
    landlock = probe_landlock()
    if not landlock.available:
        return MaskSupport(False, f"Landlock unavailable ({landlock.reason})")
    with tempfile.TemporaryDirectory(prefix="clio-mask-probe-") as scratch:
        secret, work = os.path.join(scratch, "secret"), os.path.join(scratch, "work")
        os.mkdir(secret)
        os.mkdir(work)
        token = os.path.join(secret, "auth_token")
        with open(token, "w", encoding="utf-8") as handle:
            handle.write("probe")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            refused = [port - 1 if port > 1 else port + 1] if landlock.abi >= 4 else []
            argv = [
                *landlock_shim_prefix([work], refuse_connect_ports=refused, mask_paths=[secret]),
                sys.executable,
                "-c",
                _PROBE_CHILD,
                token,
                work,
                str(port),
            ]
            try:
                done = subprocess.run(argv, capture_output=True, text=True, timeout=30)
            except (OSError, subprocess.SubprocessError) as exc:
                return MaskSupport(False, f"{type(exc).__name__}: {exc}")
        if done.returncode != 0 or done.stdout.strip() != "masked":
            tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no output"]
            return MaskSupport(False, tail[0][:300])
        with open(token, encoding="utf-8") as handle:
            if handle.read() != "probe":
                return MaskSupport(False, "the token changed under the mask")
    return MaskSupport(True)


__all__ = [
    "MASK_OPTION",
    "REASON_MASK_UNAVAILABLE",
    "SETUP_STEP",
    "MaskSupport",
    "apply_masks",
    "mask_options",
    "mask_support",
    "split_masks",
]
