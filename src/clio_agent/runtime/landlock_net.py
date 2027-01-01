"""Hold the connections of a Landlock-fenced program to this computer (stdlib only, by path).

Landlock knows TCP ports and no addresses, and nothing of UDP or Unix sockets. So the launcher
(:mod:`clio_agent.runtime.landlock_exec`) also puts a seccomp filter on the program:

* every ``connect`` waits for a helper process outside the fence. It copies the address out of
  the program once, decides, and makes the connection itself on the program's own socket, so
  the program cannot swap the address after the decision;
* what connects without ``connect`` is refused: UDP and raw sockets, TCP fast open, io_uring,
  and socket families other than IPv4, IPv6, Unix and netlink.

The helper lets through this computer's loopback, where the program's proxy listens, except the
name service (port 53), which would carry data out in the names it is asked, and a CLIO server
(one has a record named for its port): Landlock cannot close the folder with a server's access
key where the program may write around it, so the key alone would not do; the endpoints the
person declared (``sandbox.forward_tcp``); and Unix sockets, except those that control something
outside the fence (:func:`clio_agent.runtime.sandbox_codex_profile.linux_control_socket_masks`)
and abstract ones that no process of this fence listens on.

Three processes: the one CLIO started waits and passes on signals and the exit code; the helper,
its child; the program, the helper's child. A helper may take a socket out of its descendants
only (Yama's default), so orphans of the program stay its children too, and it ends with the
last of them. If the helper dies, every ``connect`` fails.

Needs Linux 5.9 on x86_64 or arm64, and a host that allows it (a container's own seccomp rules
may not). Where it cannot be set up the launcher fails, and
:func:`clio_agent.runtime.sandbox_landlock.probe_landlock_net` keeps CLIO from asking for it.
"""

from __future__ import annotations

import array
import ctypes
import errno
import ipaddress
import json
import os
import platform
import select
import signal
import socket
import struct
import threading
from collections.abc import Callable
from typing import NamedTuple, TextIO


def _ioctl(descriptor: int, request: int, argument: object, mutate: bool) -> None:
    """``fcntl.ioctl``, imported here: the module is read on every system, used on Linux."""

    import fcntl  # noqa: PLC0415 - POSIX only

    fcntl.ioctl(descriptor, request, argument, mutate)  # type: ignore[call-overload]


#: The launcher's option, first in its argv: a :class:`Policy` as JSON.
OPTION = "--hold-network="

_SECCOMP_SET_MODE_FILTER = 1
_FLAG_NEW_LISTENER = 1 << 3
_RET_ALLOW = 0x7FFF0000
_RET_ERRNO = 0x00050000
_RET_USER_NOTIF = 0x7FC00000
_IOCTL_RECV = 0xC0502100
_IOCTL_SEND = 0xC0182101
_NOTIF_SIZE = 80
_PR_SET_PDEATHSIG = 1
#: Tells the program which process CLIO started for it: that one may lead its process group.
LEADER_VARIABLE = "CLIO_FENCE_LEADER"
_PR_SET_CHILD_SUBREAPER = 36
_PR_SET_NO_NEW_PRIVS = 38
_NR_PIDFD_OPEN = 434
_NR_PIDFD_GETFD = 438
_NR_IO_URING_SETUP = 425
_MSG_FASTOPEN = 0x20000000
_SOCKADDR_MAX = 128
#: Unix, IPv4, IPv6 and netlink (which stays inside the kernel).
_FAMILIES = (1, 2, 10, 16)
_DNS_PORT = 53


class _Arch(NamedTuple):
    audit: int
    seccomp: int
    socket: int
    connect: int
    sendto: int
    sendmsg: int
    sendmmsg: int


_ARCHS = {
    "x86_64": _Arch(0xC000003E, 317, 41, 42, 44, 46, 307),
    "aarch64": _Arch(0xC00000B7, 277, 198, 203, 206, 211, 269),
}


class Policy(NamedTuple):
    """What the helper refuses and allows beyond loopback."""

    #: Folders and sockets no program of the fence connects to.
    closed: tuple[str, ...] = ()
    #: ``[address, port]`` pairs the person declared.
    allowed: tuple[tuple[str, int], ...] = ()
    #: What stays open inside ``closed``; of two that hold a socket the longer decides.
    opened: tuple[str, ...] = ()
    #: The folders where running CLIO servers keep a record named ``<port>.json``.
    servers: tuple[str, ...] = ()

    def closes(self, path: str) -> bool:
        """Whether the socket at the real ``path`` is closed to the program."""

        def longest(folders: tuple[str, ...]) -> int:
            inside = [f for f in folders if path == f or path.startswith(f.rstrip("/") + "/")]
            return max(map(len, inside), default=-1)

        return longest(self.closed) > longest(self.opened)

    def option(self) -> str:
        """This as the launcher's argument."""
        return OPTION + json.dumps(self._asdict(), separators=(",", ":"))

    @classmethod
    def parse(cls, argument: str) -> Policy:
        """The policy in :meth:`option`'s argument. Raises ``ValueError`` when it is none."""
        try:
            raw = json.loads(argument[len(OPTION) :])
            allowed = tuple((str(ip), int(port)) for ip, port in raw["allowed"])
            return cls(tuple(raw["closed"]), allowed, tuple(raw["opened"]), tuple(raw["servers"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{OPTION} is not a network policy") from exc


def _filter(arch: _Arch) -> bytes:
    """The BPF program: who may make which socket, and which calls wait for the helper."""
    code: list[tuple[int, int, int, int]] = []

    def load(offset: int) -> None:
        code.append((0x20, 0, 0, offset))  # BPF_LD | BPF_W | BPF_ABS

    def refuse(number: int) -> None:
        code.append((0x06, 0, 0, _RET_ERRNO | number))

    def argument(index: int) -> int:
        return 16 + 8 * index  # the low half; both machines are little-endian

    def on(call: int, body: Callable[[], None]) -> None:
        """Run ``body``, which ends by returning, for syscall ``call``."""
        load(0)
        at = len(code)
        code.append((0, 0, 0, 0))
        body()
        code[at] = (0x15, 0, len(code) - at - 1, call)  # BPF_JMP | BPF_JEQ

    def allow() -> None:
        code.append((0x06, 0, 0, _RET_ALLOW))

    def new_socket() -> None:
        load(argument(0))
        for family in _FAMILIES:
            code.append((0x15, 1, 0, family))  # equal: skip the next test's failure path
            code.append((0x05, 0, 0, 1))  # not equal: go on
            code.append((0x05, 0, 0, 0))  # placeholder, fixed below
        jumps = [i for i in range(len(code)) if code[i] == (0x05, 0, 0, 0)]
        refuse(errno.EAFNOSUPPORT)
        for i in jumps:
            code[i] = (0x05, 0, 0, len(code) - i - 1)
        # An internet socket is a TCP one.
        code.append((0x15, 2, 0, 2))
        code.append((0x15, 1, 0, 10))
        allow()
        load(argument(1))
        code.append((0x54, 0, 0, 0xF))  # without SOCK_CLOEXEC and SOCK_NONBLOCK
        code.append((0x15, 1, 0, 1))
        refuse(errno.EACCES)
        allow()

    def no_fast_open(flags: int) -> Callable[[], None]:
        def body() -> None:
            load(argument(flags))
            code.append((0x45, 0, 1, _MSG_FASTOPEN))  # BPF_JMP | BPF_JSET
            refuse(errno.EOPNOTSUPP)
            allow()

        return body

    load(4)
    code.append((0x15, 1, 0, arch.audit))
    refuse(errno.ENOSYS)  # another machine's calls (32-bit programs) are numbered otherwise
    if arch is _ARCHS["x86_64"]:
        load(0)
        code.append((0x35, 0, 1, 0x40000000))  # the x32 calls
        refuse(errno.ENOSYS)
    on(arch.connect, lambda: code.append((0x06, 0, 0, _RET_USER_NOTIF)))
    on(arch.socket, new_socket)
    on(arch.sendto, no_fast_open(3))
    on(arch.sendmsg, no_fast_open(2))
    on(arch.sendmmsg, no_fast_open(3))
    on(_NR_IO_URING_SETUP, lambda: refuse(errno.ENOSYS))
    allow()
    return b"".join(struct.pack("=HBBI", *instruction) for instruction in code)


def _libc() -> ctypes.CDLL:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return libc


def _checked(result: int, what: str) -> int:
    if result < 0:
        raise OSError(ctypes.get_errno(), f"{what} failed")
    return result


def _install_filter(libc: ctypes.CDLL) -> int:
    """Put the filter on this process; the helper's end of it."""
    arch = _ARCHS.get(platform.machine())
    if arch is None or os.uname().machine != platform.machine():
        raise OSError(errno.ENOSYS, f"no network filter for {platform.machine()}")
    program = _filter(arch)
    held = ctypes.create_string_buffer(program, len(program))
    # struct sock_fprog: the length in instructions, then the pointer.
    fprog = ctypes.create_string_buffer(
        struct.pack("@HP", len(program) // 8, ctypes.addressof(held))
    )
    _checked(libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "prctl(PR_SET_NO_NEW_PRIVS)")
    return _checked(
        libc.syscall(
            ctypes.c_long(arch.seccomp), _SECCOMP_SET_MODE_FILTER, _FLAG_NEW_LISTENER, fprog
        ),
        "seccomp",
    )


class _Helper:
    """The process outside the fence that makes the program's connections."""

    def __init__(self, listener: int, policy: Policy) -> None:
        self._listener = listener
        self._policy = policy
        self._allowed = {(ipaddress.ip_address(ip), port) for ip, port in policy.allowed}
        self._libc = _libc()

    def answer(self) -> None:
        """Take one waiting ``connect`` and settle it."""
        request = array.array("B", bytes(_NOTIF_SIZE))
        try:
            _ioctl(self._listener, _IOCTL_RECV, request, True)
        except OSError:
            return  # the caller was interrupted, or is gone
        token, task = struct.unpack_from("=QI", request)
        args = struct.unpack_from("=6Q", request, 32)
        try:
            taken = self._take(task, args[0] & 0xFFFFFFFF, args[1], args[2] & 0xFFFFFFFF)
        except (OSError, ValueError) as error:
            self._settle(token, getattr(error, "errno", None) or errno.EACCES)
            return
        fd, address = taken
        if os.get_blocking(fd):
            # A slow listener must not hold up the program's other connections.
            threading.Thread(
                target=self._connect, args=(token, task, fd, address), daemon=True
            ).start()
        else:
            self._connect(token, task, fd, address)

    def _take(self, task: int, fd: int, pointer: int, length: int) -> tuple[int, bytes]:
        if not 2 <= length <= _SOCKADDR_MAX:
            raise OSError(errno.EINVAL, "sockaddr length")
        with open(f"/proc/{task}/mem", "rb", buffering=0) as memory:
            address = os.pread(memory.fileno(), length, pointer)
        if len(address) != length:
            raise OSError(errno.EFAULT, "sockaddr")
        with open(f"/proc/{task}/status", encoding="ascii", errors="replace") as status:
            group = next(int(line.split()[1]) for line in status if line.startswith("Tgid:"))
        process = _checked(
            self._libc.syscall(ctypes.c_long(_NR_PIDFD_OPEN), group, 0), "pidfd_open"
        )
        try:
            taken = _checked(
                self._libc.syscall(ctypes.c_long(_NR_PIDFD_GETFD), process, fd, 0), "pidfd_getfd"
            )
        finally:
            os.close(process)
        return taken, address

    def _connect(self, token: int, task: int, fd: int, address: bytes) -> None:
        result = 0
        opened = -1
        try:
            family = struct.unpack_from("=H", address)[0]
            if family == socket.AF_UNIX:
                address, opened = self._unix(task, address)
                if address[2:3] == b"\0" and not self._ours(address[2:]):
                    raise PermissionError(errno.EACCES, "listened on outside the fence")
            elif family in (socket.AF_INET, socket.AF_INET6):
                self._internet(family, address)
            if self._libc.connect(fd, address, len(address)) != 0:
                result = ctypes.get_errno()
        except (OSError, ValueError, struct.error) as error:
            result = getattr(error, "errno", None) or errno.EACCES
        finally:
            os.close(fd)
            if opened >= 0:
                os.close(opened)
        self._settle(token, result)

    def _internet(self, family: int, address: bytes) -> None:
        port = struct.unpack_from("!H", address, 2)[0]
        ip: ipaddress.IPv4Address | ipaddress.IPv6Address
        if family == socket.AF_INET:
            ip = ipaddress.IPv4Address(address[4:8])
        else:
            ip = ipaddress.IPv6Address(address[8:24])
            ip = ip.ipv4_mapped or ip
        if (ip, port) in self._allowed:
            return
        if not (ip.is_loopback or ip.is_unspecified) or port == _DNS_PORT:
            raise PermissionError(errno.EACCES, "past the proxy")
        if any(os.path.exists(os.path.join(f, f"{port}.json")) for f in self._policy.servers):
            raise PermissionError(errno.EACCES, "a CLIO server")

    def _unix(self, task: int, address: bytes) -> tuple[bytes, int]:
        """The address to connect to, and what to close afterwards.

        The socket's file is opened here and connected to by that handle, so the name cannot
        come to mean another one after it was looked at.
        """
        name = address[2:]
        if len(name) == 0 or name[:1] == b"\0":
            return address, -1
        path = os.fsdecode(name.split(b"\0", 1)[0])
        if not path.startswith("/"):
            path = f"/proc/{task}/cwd/{path}"
        opened = os.open(path, os.O_PATH | os.O_CLOEXEC)
        real = os.readlink(f"/proc/self/fd/{opened}")
        if self._policy.closes(real):
            os.close(opened)
            raise PermissionError(errno.EACCES, "a control socket")
        handle = f"/proc/self/fd/{opened}".encode() + b"\0"
        return struct.pack("=H", socket.AF_UNIX) + handle, opened

    def _ours(self, name: bytes) -> bool:
        """Whether only processes of this fence have the abstract socket ``name`` open."""
        shown = b"@" + name[1:].replace(b"\0", b"@")
        with open("/proc/net/unix", "rb") as table:
            rows = [line.rstrip(b"\n").split(None, 7) for line in table]
        # The columns end with the inode and the name; a connection not taken yet has inode 0.
        bound = {
            f"socket:[{row[6].decode()}]"
            for row in rows
            if len(row) == 8 and row[7] == shown and row[6] != b"0"
        }
        held: set[str] = set()
        for pid in self._inside():
            try:
                held |= {os.readlink(link.path) for link in os.scandir(f"/proc/{pid}/fd")}
            except OSError:
                continue  # it has just ended
        return bool(bound) and bound <= held

    def _inside(self) -> list[int]:
        """The processes of the fence: this one's descendants, orphans included."""
        parents: dict[int, int] = {}
        for entry in os.listdir("/proc"):
            if entry.isdigit():
                try:
                    with open(f"/proc/{entry}/stat", encoding="ascii", errors="replace") as stat:
                        parents[int(entry)] = int(stat.read().rpartition(")")[2].split()[1])
                except OSError:
                    continue
        found = [os.getpid()]
        for pid in found:  # grows while it is read
            found += [child for child, parent in parents.items() if parent == pid]
        return found[1:]

    def _settle(self, token: int, number: int) -> None:
        response = array.array("B", struct.pack("=QqiI", token, 0, -number, 0))
        try:
            _ioctl(self._listener, _IOCTL_SEND, response, False)
        except OSError:
            pass  # the caller was interrupted, or is gone


def _serve(listener: int, program: int, report: int, policy: Policy) -> None:
    """Answer until no process of the fence is left; tell ``report`` how ``program`` ended."""
    libc = _libc()
    helper = _Helper(listener, policy)
    woken, wake = os.pipe()
    for end in (woken, wake):
        os.set_blocking(end, False)
    signal.set_wakeup_fd(wake)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    waiting = select.poll()
    waiting.register(listener, select.POLLIN)
    waiting.register(woken, select.POLLIN)
    while True:
        try:
            while True:
                pid, status = os.waitpid(-1, os.WNOHANG)
                if pid == 0:
                    break
                if pid == program:
                    # What it left running goes on without the process CLIO started.
                    libc.prctl(_PR_SET_PDEATHSIG, 0, 0, 0, 0)
                    os.write(report, struct.pack("=i", status))
                    os.close(report)
        except ChildProcessError:
            return  # nobody is left
        for fd, event in waiting.poll():
            if fd == woken:
                os.read(woken, 512)
            elif event & select.POLLIN:
                helper.answer()
            else:  # the filter is on no process any more
                waiting.unregister(listener)


def _start_program(libc: ctypes.CDLL, policy: Policy, report: int, run: Callable[[], int]) -> None:
    """In the helper: start the program behind the filter and serve it. Never returns."""
    ours, theirs = socket.socketpair()
    program = os.fork()
    if program == 0:
        ours.close()
        os.close(report)
        for number in (signal.SIGINT, signal.SIGQUIT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, signal.SIG_DFL)
        libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
        code = 127
        try:
            listener = _install_filter(libc)
            socket.send_fds(theirs, [b"+"], [listener])
            os.close(listener)
            theirs.close()
            code = run()
        except OSError as exc:
            print(f"landlock_exec reason=landlock_net_failed detail={exc}", file=_stderr())
        finally:
            os._exit(code)
    # Whether any of the command's processes still runs is asked of its process group. This one
    # is none of them: it leaves the group, and ends when none is left (:func:`_serve`).
    os.setpgid(0, 0)
    theirs.close()
    os.write(report, struct.pack("=i", program))
    _word, handed, _flags, _from = socket.recv_fds(ours, 1, 1)
    ours.close()
    keep = {report, *handed}
    null = os.open(os.devnull, os.O_RDWR)
    for stream in (0, 1, 2):  # the program's own are its own: nobody waits for ours to close
        os.dup2(null, stream)
    for name in os.listdir("/proc/self/fd"):
        if int(name) > 2 and int(name) not in keep:
            try:
                os.close(int(name))
            except OSError:
                pass
    if not handed:
        _pid, status = os.waitpid(program, 0)
        os.write(report, struct.pack("=i", status))
        os._exit(0)
    _serve(handed[0], program, report, policy)
    os._exit(0)


def _stderr() -> TextIO:
    import sys

    return sys.stderr


def run_held(policy: Policy, run: Callable[[], int]) -> int:
    """Run ``run``, which replaces its process with the program, behind the filter.

    Returns the program's exit code; ends by its signal when one ended it.

    Raises:
        OSError: The processes could not be started.
    """
    libc = _libc()
    result, report = os.pipe()
    os.environ[LEADER_VARIABLE] = str(os.getpid())
    helper = os.fork()
    if helper == 0:
        try:
            os.close(result)
            for number in (signal.SIGINT, signal.SIGQUIT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(number, signal.SIG_IGN)
            libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
            libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
            _start_program(libc, policy, report, run)
        finally:
            os._exit(127)
    os.close(report)

    def word() -> int | None:
        read = b""
        while len(read) < 4 and (more := os.read(result, 4 - len(read))):
            read += more
        return struct.unpack("=i", read)[0] if len(read) == 4 else None

    program = word()
    if program is None:
        return 127

    def pass_on(number: int, _frame: object) -> None:
        try:
            os.kill(program, number)
        except OSError:
            pass  # it has just ended

    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the terminal sends these to the program too
    signal.signal(signal.SIGQUIT, signal.SIG_IGN)
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGUSR1, signal.SIGUSR2):
        signal.signal(number, pass_on)
    status = word()
    if status is None:
        return 127
    if os.WIFSIGNALED(status):
        ended_by = os.WTERMSIG(status)
        if ended_by != signal.SIGKILL:
            signal.signal(ended_by, signal.SIG_DFL)
        os.kill(os.getpid(), ended_by)
    return os.waitstatus_to_exitcode(status)
