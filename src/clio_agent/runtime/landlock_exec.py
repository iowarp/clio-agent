"""Landlock launcher shim: apply the fs write-fence, then ``exec`` the real argv (#976/B2).

Landlock restricts the CALLING thread before ``exec``, so a confined subprocess must apply
its own ruleset. The :mod:`clio_agent.runtime.sandbox_landlock` rung composes
``python -m clio_agent.runtime.landlock_exec <write_root>... -- <command> <args>...``; this
module parses that argv, applies a Landlock fs **write** fence granting write access ONLY
beneath the given roots — plus WRITE_FILE on the standard writable device nodes
(``/dev/null`` etc.) so ordinary children are not broken, with reads and execution unrestricted
by default, then ``execvp``s the real command
so the child runs confined.

The handled write-access set is ABI-adaptive: on Landlock ABI >= 2 (kernel >= 5.19 — the
common case, and precisely the Ubuntu 24.04+ hosts where bwrap is broken and this rung is THE
fence) it ALSO handles + grants ``LANDLOCK_ACCESS_FS_REFER`` so a legitimate cross-directory
``rename``/``link`` BETWEEN two allowed roots (the ubiquitous stage-then-``os.replace`` atomic
write matplotlib/pandas use) succeeds instead of failing ``EXDEV`` — while an out-of-root
reparent stays denied (REFER is only granted beneath the allowed roots). The bit is NEVER
added on ABI 1 (``landlock_create_ruleset`` rejects an unknown access bit with ``EINVAL``).

NO SILENT FALLBACK (house rule): if the ruleset cannot be applied, the shim prints a typed
reason to stderr and exits non-zero — it NEVER ``exec``s unconfined (a silent fence hole is
the exact defect the campaign forbids). ``prctl(PR_SET_NO_NEW_PRIVS)`` is set first so
Landlock accepts an unprivileged ruleset.

When the argv starts with ``--refuse-connect=<port>,<port>...`` and the kernel has Landlock
ABI >= 4 (6.7), the ruleset also handles ``LANDLOCK_ACCESS_NET_CONNECT_TCP`` and allows it on
every port but those: CLIO passes the ports its own server listens on, so a confined child
cannot reach CLIO's API and answer its own permission requests (the chokepoint refuses the
same ports for proxied traffic). Landlock can only allow, so every other port is allowed one
rule at a time. The rule names a port, not a host, so those port numbers are refused on
every host. On an older ABI no network rule is applied; the ladder records that
(``landlock_net_unsupported``).

Alternatively, ``--allow-connect=<ports>`` permits TCP connect only on the named ports
(none for an empty list) and requires ABI 4. ``--refuse-exec=/init,/mnt`` restricts
execution to the other top-level directories, independently of the write roots. These
options are for workers such as WSL2 guests, not the local proxy port exception.

Kept tiny + import-light (ctypes + os only) so it starts fast on every confined spawn. The
argv split (:func:`parse_argv`) is pure and unit-tested; the syscall application only runs
on Linux at exec time (exercised in the live gate + WSL smoke).

Leading ``--mask=<path>`` options name roots the child must not see; they are hidden in a
private user and mount namespace before Landlock applies (:mod:`fence_mask`).
"""

from __future__ import annotations

import ctypes
import errno
import os
import sys
from collections.abc import Iterable
from typing import NamedTuple

from clio_agent.runtime import fence_mask

# Landlock syscall numbers (stable across arches — assigned together in 5.13).
_NR_CREATE_RULESET = 444
_NR_ADD_RULE = 445
_NR_RESTRICT_SELF = 446
_LANDLOCK_RULE_PATH_BENEATH = 1
_LANDLOCK_RULE_NET_PORT = 2
#: create_ruleset(NULL, 0, VERSION) returns the kernel's supported ABI.
_LANDLOCK_CREATE_RULESET_VERSION = 1
#: The ABI at which LANDLOCK_ACCESS_FS_REFER (cross-dir rename/link) is available (5.19).
_ABI_REFER = 2
#: The ABI at which TCP bind/connect rules are available (6.7).
ABI_NET = 4
#: LANDLOCK_ACCESS_NET_CONNECT_TCP.
_NET_CONNECT_TCP = 1 << 1
#: The leading option naming ports a confined child may not connect to.
REFUSE_CONNECT_OPTION = "--refuse-connect="
ALLOW_CONNECT_OPTION = "--allow-connect="
REFUSE_EXEC_OPTION = "--refuse-exec="

# prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) — required before an unprivileged restrict_self.
_PR_SET_NO_NEW_PRIVS = 38

# fs access-right bits (ABI 1). The WRITE-family set below is "handled" (restricted
# everywhere) and "allowed" beneath each root. EXECUTE is granted separately, never by
# virtue of a path being writable.
_FS_EXECUTE = 1 << 0
_FS_WRITE_FILE = 1 << 1
_FS_REMOVE_DIR = 1 << 4
_FS_REMOVE_FILE = 1 << 5
_FS_MAKE_CHAR = 1 << 6
_FS_MAKE_DIR = 1 << 7
_FS_MAKE_REG = 1 << 8
_FS_MAKE_SOCK = 1 << 9
_FS_MAKE_FIFO = 1 << 10
_FS_MAKE_BLOCK = 1 << 11
_FS_MAKE_SYM = 1 << 12
#: LANDLOCK_ACCESS_FS_REFER (ABI 2+): reparenting rename/link. Added to the handled+granted
#: set ONLY on ABI >= 2 so cross-dir os.replace BETWEEN allowed roots works (never on ABI 1).
_FS_REFER = 1 << 13
_HANDLED_WRITE_ACCESS = (
    _FS_WRITE_FILE
    | _FS_REMOVE_DIR
    | _FS_REMOVE_FILE
    | _FS_MAKE_CHAR
    | _FS_MAKE_DIR
    | _FS_MAKE_REG
    | _FS_MAKE_SOCK
    | _FS_MAKE_FIFO
    | _FS_MAKE_BLOCK
    | _FS_MAKE_SYM
)

#: Exit code used when the shim cannot apply the fence (a loud, typed failure — never exec).
EXIT_FENCE_FAILED = 127

#: Standard writable device nodes every program expects (``/dev/null`` above all). srt/bwrap
#: bind these automatically; the native Landlock rung must grant WRITE_FILE on them explicitly
#: or a write to ``/dev/null`` is denied — breaking nearly every child. Granted WRITE_FILE ONLY
#: (never MAKE/REMOVE, and NEVER all of ``/dev`` — that would expose block devices like
#: ``/dev/sda``), and only for the specific char nodes, so containment holds.
_WRITABLE_DEV_NODES = (
    "/dev/null",
    "/dev/zero",
    "/dev/full",
    "/dev/random",
    "/dev/urandom",
    "/dev/tty",
)
#: The shared-memory tmpfs where ``sem_open``/``shm_open`` create their objects
#: (``multiprocessing`` locks and pools). srt/bwrap mount a private one; the native rung
#: grants the host's, as it grants the temp dir, or every multiprocessing child fails.
_SHARED_MEMORY_DIR = "/dev/shm"


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _RulesetAttrNet(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64), ("handled_access_net", ctypes.c_uint64)]


class _NetPortAttr(ctypes.Structure):
    _fields_ = [("allowed_access", ctypes.c_uint64), ("port", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


class ShimArgs(NamedTuple):
    """Leading fence options, write roots and the command after the separator."""

    refused_ports: list[int]
    allowed_ports: list[int] | None
    refused_exec: tuple[str, ...]
    roots: list[str]
    command: list[str]


def parse_shim_argv(argv: list[str]) -> ShimArgs:
    """Split ``[<option>...] <root>... -- <command> <args>...``."""
    roots, command = parse_argv(argv)
    refused: list[int] | None = None
    allowed: list[int] | None = None
    refused_exec: tuple[str, ...] = ()
    while roots and roots[0].startswith("--"):
        option, sep, listed = roots.pop(0).partition("=")
        option += sep
        if option == REFUSE_EXEC_OPTION:
            if refused_exec:
                raise ValueError("landlock_exec takes only one refused exec list")
            refused_exec = tuple(listed.split(","))
            if any(os.path.dirname(p) != "/" or p in ("/", "/.", "/..") for p in refused_exec):
                raise ValueError("landlock_exec requires top-level paths for --refuse-exec")
            continue
        if option not in (ALLOW_CONNECT_OPTION, REFUSE_CONNECT_OPTION):
            raise ValueError(f"landlock_exec unknown option {option}")
        if refused is not None or allowed is not None:
            raise ValueError("landlock_exec takes only one allowed or refused port list")
        ports = [int(port) for port in listed.split(",")] if listed else []
        if any(not 1 <= port <= 65535 for port in ports):
            raise ValueError(f"landlock_exec {option} names a port out of range")
        if option == ALLOW_CONNECT_OPTION:
            allowed = ports
        else:
            refused = ports
    return ShimArgs(refused or [], allowed, refused_exec, roots, command)


def parse_argv(argv: list[str]) -> tuple[list[str], list[str]]:
    """Split ``[<root>..., "--", <command>, <args>...]`` into ``(roots, command_argv)``.

    Pure + unit-tested. ``argv`` is the shim's own args (``sys.argv[1:]``). The FIRST ``--``
    separates the write roots from the real command argv. Raises ``ValueError`` when the
    separator or the command is missing — a malformed compose is a loud failure, never a
    guess.
    """
    if "--" not in argv:
        raise ValueError("landlock_exec argv missing '--' separator between roots and command")
    split = argv.index("--")
    roots = argv[:split]
    command_argv = argv[split + 1 :]
    if not command_argv:
        raise ValueError("landlock_exec argv has no command after '--'")
    return roots, command_argv


def _syscall(libc: ctypes.CDLL, number: int, *args: object) -> int:
    libc.syscall.restype = ctypes.c_long
    return int(libc.syscall(ctypes.c_long(number), *args))


def _supported_abi(libc: ctypes.CDLL) -> int:
    """The kernel's supported Landlock ABI (>=1), else <=0 — via create_ruleset(NULL,0,VER)."""
    return _syscall(
        libc,
        _NR_CREATE_RULESET,
        None,
        ctypes.c_size_t(0),
        ctypes.c_uint(_LANDLOCK_CREATE_RULESET_VERSION),
    )


def handled_access_for_abi(abi: int) -> int:
    """The write-access mask to handle+grant for ``abi``: WRITE family, plus REFER on ABI>=2.

    REFER (cross-dir rename/link) is added ONLY on ABI >= 2 — on ABI 1 an unknown access bit
    makes ``landlock_create_ruleset`` fail ``EINVAL``, so the mask must stay ABI-1-clean there.
    """
    if abi >= _ABI_REFER:
        return _HANDLED_WRITE_ACCESS | _FS_REFER
    return _HANDLED_WRITE_ACCESS


def _add_path_rule(libc: ctypes.CDLL, ruleset_fd: int, path: str, access: int) -> None:
    """Grant ``access`` beneath ``path`` in the ruleset. Absent paths are skipped (grant nothing).

    Raises ``OSError`` only on a real ``landlock_add_rule`` failure — a not-yet-created writable
    root / an absent optional dev node is not an error (it simply grants nothing).
    """
    try:
        # O_PATH is Linux-only (absent from Windows typeshed); this module only
        # ever executes under Linux landlock, so the fallback value is dead code
        # that exists purely to keep cross-platform type-checking clean.
        fd = os.open(path, getattr(os, "O_PATH", 0))
    except OSError:
        return
    try:
        rule = _PathBeneathAttr(allowed_access=access, parent_fd=fd)
        rc = _syscall(
            libc,
            _NR_ADD_RULE,
            ctypes.c_int(ruleset_fd),
            ctypes.c_uint(_LANDLOCK_RULE_PATH_BENEATH),
            ctypes.byref(rule),
            ctypes.c_uint(0),
        )
        if rc != 0:
            raise OSError(ctypes.get_errno(), f"landlock_add_rule failed for {path}")
    finally:
        os.close(fd)


def _allow_connect(libc: ctypes.CDLL, ruleset_fd: int, ports: Iterable[int]) -> None:
    """Grant TCP connect on the supplied ports (Landlock rules only allow)."""

    # About 65k calls on every confined spawn: bind everything once and pass plain ints
    # (each argument is int-sized), which keeps the loop near 60 ms rather than 150.
    libc.syscall.restype = ctypes.c_long
    syscall = libc.syscall
    rule = _NetPortAttr(allowed_access=_NET_CONNECT_TCP, port=0)
    ref = ctypes.byref(rule)
    for port in ports:
        rule.port = port
        if syscall(_NR_ADD_RULE, ruleset_fd, _LANDLOCK_RULE_NET_PORT, ref, 0) != 0:
            raise OSError(ctypes.get_errno(), f"landlock_add_rule failed for port {port}")


def apply_write_fence(
    roots: list[str],
    refused_connect_ports: list[int] | tuple[int, ...] = (),
    *,
    allowed_connect_ports: list[int] | None = None,
    refused_exec: tuple[str, ...] = (),
) -> None:
    """Apply a Landlock fs WRITE fence granting write access only beneath ``roots`` (+ dev nodes).

    Raises ``OSError`` on any syscall failure (the caller maps it to a loud, typed exit).
    Roots that do not exist on disk are skipped (a fence over a not-yet-created cache dir is
    not a failure); at least the ruleset itself is always applied, so an empty/incorrect root
    set fences MORE, never less. On ABI >= 2 the mask includes REFER so a cross-dir
    ``os.replace`` between two allowed roots is permitted (containment preserved — REFER is
    granted only beneath the roots, so an out-of-root reparent stays denied). The standard
    writable device nodes (:data:`_WRITABLE_DEV_NODES`, ``/dev/null`` etc.) are granted
    WRITE_FILE so ordinary children are not broken by the fence. On ABI >= 4, TCP connect
    to ``refused_connect_ports`` is refused and every other port stays allowed.
    An explicit allowlist instead requires ABI 4, even when empty. With ``refused_exec``,
    grant execution only below the remaining top-level directories.
    """
    if allowed_connect_ports is not None and refused_connect_ports:
        raise OSError(errno.EINVAL, "conflicting TCP connect policies")
    libc = ctypes.CDLL(None, use_errno=True)
    # No-new-privs first, or restrict_self is rejected for an unprivileged process.
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS) failed")

    abi = _supported_abi(libc)
    if abi < 1:
        raise OSError(ctypes.get_errno() or 38, "landlock unavailable (create_ruleset version)")
    handled = handled_access_for_abi(abi)
    if allowed_connect_ports is not None and abi < ABI_NET:
        raise OSError(errno.EOPNOTSUPP, f"TCP connect allowlist requires Landlock ABI {ABI_NET}")
    ports: Iterable[int] | None = allowed_connect_ports
    if refused_connect_ports and abi >= ABI_NET:
        refused = set(refused_connect_ports)
        ports = (port for port in range(65536) if port not in refused)
    fs_mask = handled | (_FS_EXECUTE if refused_exec else 0)

    attr: ctypes.Structure = (
        _RulesetAttrNet(handled_access_fs=fs_mask, handled_access_net=_NET_CONNECT_TCP)
        if ports is not None
        else _RulesetAttr(handled_access_fs=fs_mask)
    )
    ruleset_fd = _syscall(
        libc, _NR_CREATE_RULESET, ctypes.byref(attr), ctypes.sizeof(attr), ctypes.c_uint(0)
    )
    if ruleset_fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset failed")
    try:
        for root in roots:
            _add_path_rule(libc, ruleset_fd, root, handled)
        # Standard writable device nodes — WRITE_FILE only (never MAKE/REMOVE, never all of /dev).
        for node in _WRITABLE_DEV_NODES:
            _add_path_rule(libc, ruleset_fd, node, _FS_WRITE_FILE)
        _add_path_rule(libc, ruleset_fd, _SHARED_MEMORY_DIR, handled)
        if ports is not None:
            _allow_connect(libc, ruleset_fd, ports)
        if refused_exec:
            # A top-level alias such as /bin -> /usr/bin must not re-grant a refused tree.
            if any(os.path.islink(path) for path in refused_exec):
                raise OSError(errno.EINVAL, "refused exec paths must not be symlinks")
            with os.scandir("/") as entries:
                for entry in entries:
                    if entry.path not in refused_exec and entry.is_dir(follow_symlinks=False):
                        _add_path_rule(libc, ruleset_fd, entry.path, _FS_EXECUTE)
        if _syscall(libc, _NR_RESTRICT_SELF, ctypes.c_int(ruleset_fd), ctypes.c_uint(0)) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self failed")
    finally:
        os.close(ruleset_fd)


def main(argv: list[str] | None = None) -> int:
    """Parse argv, apply the write fence, then ``execvp`` the real command (never returns on ok).

    On a parse or fence-application failure prints ``reason=<...>`` to stderr and returns a
    non-zero exit WITHOUT exec — the confined spawn fails loud rather than running unconfined.
    """
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        masks, raw = fence_mask.split_masks(raw)
        shim = parse_shim_argv(raw)
    except ValueError as exc:
        print(f"landlock_exec reason=argv_malformed detail={exc}", file=sys.stderr)
        return EXIT_FENCE_FAILED
    try:
        fence_mask.apply_masks(masks)
    except OSError as exc:
        print(
            f"landlock_exec reason={fence_mask.REASON_MASK_UNAVAILABLE} detail={exc}",
            file=sys.stderr,
        )
        return EXIT_FENCE_FAILED
    try:
        apply_write_fence(
            shim.roots,
            shim.refused_ports,
            allowed_connect_ports=shim.allowed_ports,
            refused_exec=shim.refused_exec,
        )
    except OSError as exc:
        print(f"landlock_exec reason=landlock_apply_failed detail={exc}", file=sys.stderr)
        return EXIT_FENCE_FAILED
    try:
        os.execvp(shim.command[0], shim.command)
    except OSError as exc:  # exec failed — report loud, do not fall through unconfined
        print(f"landlock_exec reason=exec_failed detail={exc}", file=sys.stderr)
        return EXIT_FENCE_FAILED
    return 0  # unreachable on a successful exec


if __name__ == "__main__":
    raise SystemExit(main())
