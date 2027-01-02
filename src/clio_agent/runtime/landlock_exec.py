"""Landlock launcher shim: apply the fs write-fence, then ``exec`` the real argv (#976/B2).

Landlock restricts the CALLING thread before ``exec``, so a confined subprocess must apply
its own ruleset. The :mod:`clio_agent.runtime.sandbox_landlock` rung composes
``python landlock_exec.py <write_root>... -- <command> <args>...``; this
module parses that argv, applies a Landlock fs **write** fence granting write access ONLY
beneath the given roots — plus WRITE_FILE on the standard writable device nodes
(``/dev/null`` etc.) so ordinary children are not broken — then ``execvp``s the real command
so the child runs confined. It runs by its file path, not as a module, so nothing of CLIO's
package is imported on the way.

Reads stay open unless the argv has ``--reads=<json>`` (:class:`Reads`). Landlock only
allows, it cannot deny a folder under an allowed one, so what a child may not read is
applied as an allow list of everything beside it (:func:`readable_beside`), worked out here,
just before the ``exec``. A file that appears later beside a protected folder is therefore
not readable either.

A child of a root server keeps root's file access but not the capabilities that let it look
into other processes (:data:`_OUTWARD_CAPABILITIES`): with them the kernel hands out another
process's environment without asking Landlock, and CLIO's own holds the person's keys.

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

When the argv starts with ``--hold-network=<json>`` the program also reaches no other computer
except through its proxy (:mod:`clio_agent.runtime.landlock_net`); if that cannot be set up the
shim fails the same way.

Kept tiny + import-light (the standard library only) so it starts fast on every confined spawn. The
argv split (:func:`parse_argv`) is pure and unit-tested; the syscall application only runs
on Linux at exec time (exercised in the live gate + WSL smoke).
"""

from __future__ import annotations

import ctypes
import importlib.util
import json
import os
import platform
import struct
import sys
from collections.abc import Sequence
from types import ModuleType
from typing import NamedTuple

# Landlock syscall numbers (stable across arches — assigned together in 5.13).
_NR_CREATE_RULESET = 444
_NR_ADD_RULE = 445
_NR_RESTRICT_SELF = 446
_LANDLOCK_RULE_PATH_BENEATH = 1
#: create_ruleset(NULL, 0, VERSION) returns the kernel's supported ABI.
_LANDLOCK_CREATE_RULESET_VERSION = 1
#: The ABI at which LANDLOCK_ACCESS_FS_REFER (cross-dir rename/link) is available (5.19).
_ABI_REFER = 2
#: The option, after the network one, saying what the child may read (:class:`Reads` as JSON).
READS_OPTION = "--reads="
#: The option before it, for the network (``landlock_net.Policy``).
HOLD_NETWORK_OPTION = "--hold-network="

# prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) — required before an unprivileged restrict_self.
_PR_SET_NO_NEW_PRIVS = 38
# prctl(PR_CAPBSET_DROP, cap): root regains, on exec, what its bounding set still holds.
_PR_CAPBSET_READ = 23
_PR_CAPBSET_DROP = 24
#: CAP_SYS_PTRACE, CAP_SYS_ADMIN and CAP_PERFMON: each reads another process's memory and
#: environment past Landlock's own check. An ordinary account has none of them.
_OUTWARD_CAPABILITIES = (19, 21, 38)

# fs access-right bits (ABI 1). The WRITE-family set below is "handled" (restricted
# everywhere) and "allowed" beneath each root; EXECUTE(1<<0)/READ_FILE(1<<2)/READ_DIR(1<<3)
# are not handled unless ``--reads`` asks for it; EXECUTE never is.
_FS_READ_FILE = 1 << 2
_FS_READ_DIR = 1 << 3
_READ_ACCESS = _FS_READ_FILE | _FS_READ_DIR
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
#: What any program reads to start, for a child that reads only what is listed: the folders
#: Codex's ``:minimal`` set names, the kernel's own files and the resolver's configuration.
PLATFORM_READS = (
    "/bin",
    "/sbin",
    "/usr",
    "/etc",
    "/lib",
    "/lib32",
    "/lib64",
    "/libx32",
    "/nix/store",
    "/run/current-system/sw",
    "/run/systemd/resolve",
    "/proc",
    "/sys/devices/system",
    "/sys/fs/cgroup",
    "/dev/pts",
    "/dev/shm",
)


class Reads(NamedTuple):
    """What a child reads: everything beside ``denied``, or with ``strict`` only ``roots``.

    A root under a denied folder stays readable; of two that cover a path the longer one
    decides. ``names`` lets the child list every folder, so only contents are withheld.
    ``no_keys`` withholds the kernel's keyring, where Kerberos may keep tickets: no folder, and
    the same for every program of the person, so its system calls are refused.
    """

    denied: tuple[str, ...] = ()
    roots: tuple[str, ...] = ()
    strict: bool = False
    names: bool = False
    no_keys: bool = False

    def option(self) -> str:
        """This as the shim's ``--reads=`` argument."""
        return READS_OPTION + json.dumps(self._asdict(), separators=(",", ":"))


def _under(path: str, root: str) -> bool:
    """Whether ``path`` is ``root`` or inside it, as this system compares names."""
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def readable_beside(top: str, denied: Sequence[str], opened: Sequence[str] = ()) -> list[str]:
    """The fewest paths under ``top`` that cover all of it but ``denied``.

    ``denied`` and ``opened`` are real paths. ``opened`` ones are readable again under a
    denied folder; where two cover a path the longer one decides, and ``opened`` wins a tie.
    A link is left out, since what it leads to is reached by its real path.
    """
    found: list[str] = []
    rules = [(rule, True) for rule in opened] + [(rule, False) for rule in denied]

    def visit(path: str, real: str) -> None:
        covering = [rule for rule in rules if _under(real, rule[0])]
        readable = max(covering, key=lambda rule: (len(rule[0]), rule[1]), default=("", True))[1]
        inner = {rule for rule, shown in rules if shown != readable and _under(rule, real)}
        if not inner - {real}:
            if readable:
                found.append(path)
            return
        try:
            with os.scandir(path) as listing:
                entries = sorted((entry.name, entry.is_symlink()) for entry in listing)
        except OSError:
            return  # the person cannot list it either
        for name, link in entries:
            child = os.path.join(path, name)
            if link:
                continue
            target = os.path.join(real, name)
            if readable and not any(_under(rule, target) for rule in inner):
                found.append(child)  # an ordinary neighbour: nothing in it differs
            else:
                visit(child, target)

    visit(top, os.path.realpath(top))
    return found


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def parse_shim_argv(argv: list[str]) -> tuple[str, Reads | None, list[str], list[str]]:
    """Split ``[--hold-network=<json>] [--reads=<json>] <root>... -- <command> <args>...``.

    Returns ``(network option, reads, roots, command_argv)``. The options are recognised only
    before the first root, so a root can never be mistaken for one. Raises ``ValueError`` on
    a malformed option, as :func:`parse_argv` does on a malformed split.
    """
    network = ""
    if argv and argv[0].startswith(HOLD_NETWORK_OPTION):
        network, argv = argv[0], argv[1:]
    reads: Reads | None = None
    if argv and argv[0].startswith(READS_OPTION):
        try:
            raw = json.loads(argv[0][len(READS_OPTION) :])
            reads = Reads(**{**raw, "denied": tuple(raw["denied"]), "roots": tuple(raw["roots"])})
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"landlock_exec {READS_OPTION} is not a read list") from exc
        argv = argv[1:]
    roots, command_argv = parse_argv(argv)
    return network, reads, roots, command_argv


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


#: ``add_key``, ``request_key`` and ``keyctl`` by machine and, for a 32-bit program on it, by the
#: numbers of that: what seccomp calls the machine, then the calls.
_KEY_CALLS: dict[str, dict[int, tuple[int, ...]]] = {
    "x86_64": {
        0xC000003E: (248, 249, 250, 0x40000000 + 248, 0x40000000 + 249, 0x40000000 + 250),
        0x40000003: (286, 287, 288),
    },
    "aarch64": {0xC00000B7: (217, 218, 219), 0x40000028: (309, 310, 311)},
    "ppc64le": {0xC0000015: (269, 270, 271)},
}
_PR_SET_SECCOMP = 22
_SECCOMP_MODE_FILTER = 2


def _close_keys(libc: ctypes.CDLL) -> None:
    """Refuse this process and its children the kernel's keyring, as permission denied.

    Raises:
        OSError: The filter could not be set, or this machine's calls are not known.
    """
    machines = _KEY_CALLS.get(platform.machine())
    if machines is None:
        raise OSError(38, f"no key filter for {platform.machine()}")
    code: list[tuple[int, int, int, int]] = []
    for audit, calls in machines.items():
        block = [(0x20, 0, 0, 0)]  # the call's number
        block += [(0x15, len(calls) - at, 0, call) for at, call in enumerate(calls)]
        block += [(0x06, 0, 0, 0x7FFF0000), (0x06, 0, 0, 0x00050000 | 13)]  # allow, EACCES
        code += [(0x20, 0, 0, 4), (0x15, 0, len(block), audit), *block]
    code.append((0x06, 0, 0, 0x7FFF0000))
    program = b"".join(struct.pack("=HBBI", *instruction) for instruction in code)
    held = ctypes.create_string_buffer(program, len(program))
    filter_ = ctypes.create_string_buffer(
        struct.pack("@HP", len(code), ctypes.addressof(held))  # struct sock_fprog
    )
    if libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, filter_, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_SECCOMP) for the keyring failed")


def _readable(reads: Reads) -> list[str]:
    """Every path to allow reading under, for ``reads``."""
    # The roots by name too: another fence may have closed the folder they are found through.
    tops = (*PLATFORM_READS, *_WRITABLE_DEV_NODES) if reads.strict else ("/",)
    return [
        path
        for top in dict.fromkeys((*tops, *reads.roots))
        for path in readable_beside(top, reads.denied, reads.roots)
    ]


def apply_fence(roots: list[str], reads: Reads | None = None) -> None:
    """Apply a Landlock fs WRITE fence granting write access only beneath ``roots`` (+ dev nodes).

    Raises ``OSError`` on any syscall failure (the caller maps it to a loud, typed exit).
    Roots that do not exist on disk are skipped (a fence over a not-yet-created cache dir is
    not a failure); at least the ruleset itself is always applied, so an empty/incorrect root
    set fences MORE, never less. On ABI >= 2 the mask includes REFER so a cross-dir
    ``os.replace`` between two allowed roots is permitted (containment preserved — REFER is
    granted only beneath the roots, so an out-of-root reparent stays denied). The standard
    writable device nodes (:data:`_WRITABLE_DEV_NODES`, ``/dev/null`` etc.) are granted
    WRITE_FILE so ordinary children are not broken by the fence. ``reads`` adds the read fence.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    # No-new-privs first, or restrict_self is rejected for an unprivileged process.
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS) failed")

    for capability in _OUTWARD_CAPABILITIES if os.geteuid() == 0 else ():
        if libc.prctl(_PR_CAPBSET_READ, capability, 0, 0, 0) == 1 and (
            libc.prctl(_PR_CAPBSET_DROP, capability, 0, 0, 0) != 0
        ):
            raise OSError(ctypes.get_errno(), f"prctl(PR_CAPBSET_DROP, {capability}) failed")

    abi = _supported_abi(libc)
    if abi < 1:
        raise OSError(ctypes.get_errno() or 38, "landlock unavailable (create_ruleset version)")
    writable = handled_access_for_abi(abi)
    handled = writable | (_READ_ACCESS if reads is not None else 0)
    attr = _RulesetAttr(handled_access_fs=handled)
    ruleset_fd = _syscall(
        libc, _NR_CREATE_RULESET, ctypes.byref(attr), ctypes.sizeof(attr), ctypes.c_uint(0)
    )
    if ruleset_fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset failed")
    try:
        for root in roots:
            _add_path_rule(libc, ruleset_fd, root, writable)
        # Standard writable device nodes: WRITE_FILE only (never MAKE/REMOVE, never /dev).
        for node in _WRITABLE_DEV_NODES:
            _add_path_rule(libc, ruleset_fd, node, _FS_WRITE_FILE)
        _add_path_rule(libc, ruleset_fd, _SHARED_MEMORY_DIR, writable)
        if reads is not None:
            for path in _readable(reads):
                access = _READ_ACCESS if os.path.isdir(path) else _FS_READ_FILE
                _add_path_rule(libc, ruleset_fd, path, access)
            if reads.names:
                _add_path_rule(libc, ruleset_fd, "/", _FS_READ_DIR)
        if _syscall(libc, _NR_RESTRICT_SELF, ctypes.c_int(ruleset_fd), ctypes.c_uint(0)) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self failed")
        if reads is not None and reads.no_keys:
            _close_keys(libc)
    finally:
        os.close(ruleset_fd)


def _exec_fenced(reads: Reads | None, roots: list[str], command_argv: list[str]) -> int:
    """Apply the fence and become the command; a typed failure's exit code otherwise."""
    try:
        apply_fence(roots, reads)
    except OSError as exc:
        print(f"landlock_exec reason=landlock_apply_failed detail={exc}", file=sys.stderr)
        return EXIT_FENCE_FAILED
    try:
        os.execvp(command_argv[0], command_argv)
    except OSError as exc:  # exec failed — report loud, do not fall through unconfined
        # In the words of the other fence's helper (``net_udp_client``), which name the program.
        print(f"clio: could not run {command_argv[0]}: {exc}", file=sys.stderr)
    return EXIT_FENCE_FAILED


def _network() -> ModuleType:
    """:mod:`clio_agent.runtime.landlock_net`, beside this file: nothing of CLIO is on the path."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "landlock_net.py")
    spec = importlib.util.spec_from_file_location("landlock_net", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["landlock_net"] = module
    spec.loader.exec_module(module)
    return module


def main(argv: list[str] | None = None) -> int:
    """Parse argv, apply the fence, then ``execvp`` the real command (never returns on ok).

    On a parse or fence-application failure prints ``reason=<...>`` to stderr and returns a
    non-zero exit WITHOUT exec — the confined spawn fails loud rather than running unconfined.
    With the network held the command runs in a child process and this returns its exit code.
    """
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        network, reads, roots, command_argv = parse_shim_argv(raw)
        net = _network() if network else None
        policy = net.Policy.parse(network) if net is not None else None
    except ValueError as exc:
        print(f"landlock_exec reason=argv_malformed detail={exc}", file=sys.stderr)
        return EXIT_FENCE_FAILED
    if net is None:
        return _exec_fenced(reads, roots, command_argv)
    try:
        return int(net.run_held(policy, lambda: _exec_fenced(reads, roots, command_argv)))
    except OSError as exc:
        print(f"landlock_exec reason=landlock_net_failed detail={exc}", file=sys.stderr)
        return EXIT_FENCE_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
