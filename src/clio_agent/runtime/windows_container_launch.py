"""Start a program in a Windows AppContainer of its own (stdlib only, run by path).

CLIO starts ``python -I -S -B windows_container_launch.py <json> -- <argv>`` where it would start
``codex sandbox ... -- <argv>``. The JSON names the container's ``capabilities``, each of them the
key to folders :mod:`clio_agent.runtime.windows_containers` gave it, and the ``ports`` of CLIO's
it may reach: its channel of CLIO's proxy, and for a server the loopback publisher.

Outside, as the person, this makes the container, starts the program in it suspended with this
process's standard streams, puts it in a job that ends with this process, and waits. Windows gives
a container no network, so this also serves one named pipe for each port that only that container
opens, and passes each connection on to the port.

Inside, the same file runs first (``inside``): it listens on the container's own loopback, which
no other container and no program of the person's reaches, sends each connection through the pipe,
and starts the program with the variables naming that listener. ``CLIO_CONTAINER`` tells a
program where it is, and Python finds what its library needs there (``_container_site``).

The program's process is closed to all but the person, the system and its container.
"""

from __future__ import annotations

import ctypes as ct
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any

#: How every container of CLIO's begins; the process that made it follows.
PREFIX = "clio.fence."
#: This program's own failure, as distinct from the program's.
FAILED = 125
#: Windows replaces these for a container. What CLIO chose is set again inside.
_REPLACED = ("LOCALAPPDATA", "APPDATA", "TEMP", "TMP")
_CHUNK = 65536

_Pointer, _Dword, _Text, _Bool = ct.c_void_p, ct.c_uint32, ct.c_wchar_p, ct.c_int
_Size = ct.c_size_t


class _Sid(ct.Structure):
    _fields_ = [("sid", _Pointer), ("attributes", _Dword)]


class _Capabilities(ct.Structure):
    _fields_ = [
        *(("container", _Pointer), ("items", _Pointer)),
        *(("count", _Dword), ("reserved", _Dword)),
    ]


class _Security(ct.Structure):
    _fields_ = [("size", _Dword), ("descriptor", _Pointer), ("inherit", _Bool)]


class _Startup(ct.Structure):
    _fields_ = [
        ("cb", _Dword),
        *((name, _Text) for name in ("reserved", "desktop", "title")),
        *((name, _Dword) for name in ("x", "y", "wide", "high", "columns", "rows", "fill")),
        ("flags", _Dword),
        *(("show", ct.c_uint16), ("size2", ct.c_uint16), ("reserved2", _Pointer)),
        *((name, _Pointer) for name in ("stdin", "stdout", "stderr")),
        ("attributes", _Pointer),  # STARTUPINFOEXW
    ]


class _Process(ct.Structure):
    _fields_ = [
        *(("process", _Pointer), ("thread", _Pointer)),
        *(("pid", _Dword), ("tid", _Dword)),
    ]


class _JobLimits(ct.Structure):
    _fields_ = [
        *(("process_time", ct.c_int64), ("job_time", ct.c_int64), ("flags", _Dword)),
        *(("least", _Size), ("most", _Size), ("active", _Dword), ("affinity", _Size)),
        *(("priority", _Dword), ("scheduling", _Dword)),
        *(("io", ct.c_uint64 * 6), ("sizes", _Size * 4)),
    ]


def own_python() -> str:
    """The Python that runs this file inside a container: the one an environment was made from,
    since the environment's own starter looks its path up in full, which is refused there."""
    return getattr(sys, "_base_executable", None) or sys.executable


def package_sid(name: str) -> str:
    """The SID Windows derives from a container's name."""
    return "S-1-15-2-" + _parts(name.lower(), 7)


def capability_sid(name: str) -> str:
    """The SID Windows derives from a capability's name."""
    return "S-1-15-3-1024-" + _parts(name.upper(), 8)


def _parts(name: str, count: int) -> str:
    digest = hashlib.sha256(name.encode("utf-16-le")).digest()
    numbers = (int.from_bytes(digest[4 * i : 4 * i + 4], "little") for i in range(count))
    return "-".join(map(str, numbers))


def _dll(name: str, rows: Mapping[str, tuple[Any, list[Any]]]) -> Any:
    dll = ct.WinDLL(name, use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    for function, (result, arguments) in rows.items():
        entry = getattr(dll, function)
        entry.restype, entry.argtypes = result, arguments
    return dll


def _error() -> int:
    return int(ct.get_last_error())  # type: ignore[attr-defined,unused-ignore]


def _check(done: Any, what: str) -> Any:
    if not done:
        raise OSError(f"{what}: Windows error {_error()}")
    return done


class _Windows:
    """The functions this needs, each with its argument types."""

    def __init__(self) -> None:
        p, d, w, b = _Pointer, _Dword, _Text, _Bool
        self.kernel = _dll(
            "kernel32",
            {
                "GetCurrentProcess": (p, []),
                "GetStdHandle": (p, [d]),
                "SetHandleInformation": (b, [p, d, d]),
                "CloseHandle": (b, [p]),
                "InitializeProcThreadAttributeList": (b, [p, d, d, p]),
                "UpdateProcThreadAttribute": (b, [p, d, _Size, p, _Size, p, p]),
                "CreateJobObjectW": (p, [p, w]),
                "SetInformationJobObject": (b, [p, ct.c_int, p, d]),
                "AssignProcessToJobObject": (b, [p, p]),
                "TerminateProcess": (b, [p, d]),
                "ResumeThread": (d, [p]),
                "WaitForSingleObject": (d, [p, d]),
                "GetExitCodeProcess": (b, [p, p]),
                "CreateNamedPipeW": (p, [w, d, d, d, d, d, d, p]),
            },
        )
        self.security = _dll(
            "advapi32",
            {
                "OpenProcessToken": (b, [p, d, p]),
                "GetTokenInformation": (b, [p, ct.c_int, p, d, p]),
                "SetTokenInformation": (b, [p, ct.c_int, p, d]),
                "CreateRestrictedToken": (b, [p, d, d, p, d, p, d, p, p]),
                "CreateProcessAsUserW": (b, [p, w, p, p, p, b, d, p, w, p, p]),
                "ConvertSidToStringSidW": (b, [p, p]),
                "ConvertStringSidToSidW": (b, [w, p]),
                "ConvertStringSecurityDescriptorToSecurityDescriptorW": (b, [w, d, p, p]),
                "GetSecurityDescriptorDacl": (b, [p, p, p, p]),
            },
        )
        self.profiles = _dll(
            "userenv",
            {
                "CreateAppContainerProfile": (ct.c_int32, [w, w, w, p, d, p]),
                "DeleteAppContainerProfile": (ct.c_int32, [w]),
            },
        )

    def sid(self, text: str) -> Any:
        found = _Pointer()
        _check(self.security.ConvertStringSidToSidW(text, ct.byref(found)), f"the SID {text}")
        return found

    def descriptor(self, sddl: str) -> Any:
        found = _Pointer()
        convert = self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW
        _check(convert(sddl, 1, ct.byref(found), None), f"the access list {sddl}")
        return found

    def own_token(self) -> Any:
        token, own = _Pointer(), self.kernel.GetCurrentProcess()
        _check(self.security.OpenProcessToken(own, 0xF01FF, ct.byref(token)), "the own token")
        return token

    def person(self, token: Any) -> str:
        buffer, need, text = ct.create_string_buffer(256), _Dword(), ct.c_wchar_p()
        ask = self.security.GetTokenInformation
        _check(ask(token, 1, buffer, len(buffer), ct.byref(need)), "the person's SID")
        sid = _Pointer.from_buffer(buffer, 0)
        _check(self.security.ConvertSidToStringSidW(sid, ct.byref(text)), "the SID's text")
        return str(text.value)


# ---- outside the container --------------------------------------------------------------------


def _closed_token(windows: _Windows, own: Any, person: str) -> Any:
    """The person's token without privileges; what it makes is open to them and the system only."""
    token, acl, present, default = _Pointer(), _Pointer(), _Bool(), _Bool()
    made = windows.security.CreateRestrictedToken(
        own, 0x1, 0, None, 0, None, 0, None, ct.byref(token)
    )
    _check(made, "a token without privileges")
    descriptor = windows.descriptor(f"D:(A;;GA;;;{person})(A;;GA;;;SY)")
    got = windows.security.GetSecurityDescriptorDacl(
        descriptor, ct.byref(present), ct.byref(acl), ct.byref(default)
    )
    _check(got, "the access list")
    done = windows.security.SetTokenInformation(token, 6, ct.byref(acl), ct.sizeof(acl))
    _check(done, "the access list of what it makes")
    return token


def start(
    windows: _Windows, argv: Sequence[str], name: str, capabilities: Sequence[str], person: str
) -> _Process:
    """Start ``argv`` suspended in the container ``name`` with this process's streams."""
    token = _closed_token(windows, windows.own_token(), person)
    package = package_sid(name)
    streams = []
    for number in (-10, -11, -12):
        handle = windows.kernel.GetStdHandle(number & 0xFFFFFFFF)
        streams.append(None if handle in (None, _Pointer(-1).value) else handle)
        if streams[-1] is not None:
            windows.kernel.SetHandleInformation(handle, 1, 1)
    given = list(dict.fromkeys(handle for handle in streams if handle is not None))
    handles = (_Pointer * max(len(given), 1))(*given)
    items = (_Sid * max(len(capabilities), 1))()
    for item, text in zip(items, capabilities, strict=False):
        item.sid, item.attributes = windows.sid(text).value, 4
    contained = _Capabilities(
        windows.sid(package).value, ct.cast(items, _Pointer).value, len(capabilities), 0
    )
    attributes: list[tuple[int, Any, int]] = [
        (0x20009, ct.byref(contained), ct.sizeof(contained)),
    ]
    if given:  # and no other handle of this process
        attributes.append((0x20002, handles, ct.sizeof(_Pointer) * len(given)))
    size = _Size()
    prepare = windows.kernel.InitializeProcThreadAttributeList
    prepare(None, len(attributes), 0, ct.byref(size))
    block = ct.create_string_buffer(size.value)
    _check(prepare(block, len(attributes), 0, ct.byref(size)), "the start attributes")
    for number, value, length in attributes:
        update = windows.kernel.UpdateProcThreadAttribute
        _check(update(block, 0, number, value, length, None, None), f"attribute {number:#x}")
    info = _Startup(cb=ct.sizeof(_Startup), flags=0x100)  # STARTF_USESTDHANDLES
    info.stdin, info.stdout, info.stderr = streams
    info.attributes = ct.cast(block, _Pointer).value
    everyone = f"(A;;0x1fffff;;;{person})(A;;0x1fffff;;;SY)(A;;0x1fffff;;;{package})"
    descriptor = windows.descriptor(f"D:P{everyone}")
    closed = _Security(ct.sizeof(_Security), descriptor.value, False)
    found, line = _Process(), ct.create_unicode_buffer(subprocess.list2cmdline(list(argv)))
    done = windows.security.CreateProcessAsUserW(
        *(token, None, line, ct.byref(closed), ct.byref(closed), bool(given)),
        # with attributes, no window, suspended; the environment is this process's
        *(0x80000 | 0x08000000 | 0x4, None, None, ct.byref(info), ct.byref(found)),
    )
    _check(done, f"starting {argv[0]} in the container")
    windows.kernel.CloseHandle(token)
    return found


def _carry(link: Any, sock: socket.socket) -> None:
    """Copy both ways between a pipe and a socket until each side has said its last."""

    def up() -> None:
        try:
            while data := sock.recv(_CHUNK):
                link.send_bytes(b"+" + data)
            link.send_bytes(b".")
        except (OSError, ValueError):
            link.close()

    other = threading.Thread(target=up, daemon=True)
    other.start()
    try:
        while (data := link.recv_bytes())[:1] == b"+":
            sock.sendall(data[1:])
        sock.shutdown(socket.SHUT_WR)
    except (EOFError, OSError, ValueError):
        sock.close()
    other.join()
    link.close()
    sock.close()


def serve_port(windows: _Windows, address: str, package: str, person: str, port: int) -> None:
    """Serve the pipe ``address`` to the container ``package``: each connection goes to ``port``."""
    import _winapi  # noqa: PLC0415 - Windows only
    from multiprocessing.connection import (  # type: ignore[attr-defined,unused-ignore]  # noqa: PLC0415
        PipeConnection,
    )

    # A container runs at low integrity, which the last part lets write here.
    sddl = f"D:P(A;;GA;;;{person})(A;;GRGW;;;{package})S:(ML;;NW;;;LW)"
    security = _Security(ct.sizeof(_Security), windows.descriptor(sddl).value, False)

    def instance(first: bool) -> Any:
        # both ways, overlapped, and nobody else's pipe of that name
        mode = 0x40000003 | (0x00080000 if first else 0)
        handle = windows.kernel.CreateNamedPipeW(
            address, mode, 0xE, 255, _CHUNK, _CHUNK, 0, ct.byref(security)
        )
        return _check(handle not in (None, _Pointer(-1).value) and handle, "a port's pipe")

    def connected(handle: int) -> None:
        link = PipeConnection(handle)
        try:
            sock = socket.create_connection(("127.0.0.1", port), 10)
            sock.settimeout(None)
        except OSError:
            link.close()
            return
        _carry(link, sock)

    def serve(handle: int) -> None:
        connect: Any = _winapi.ConnectNamedPipe  # type: ignore[attr-defined,unused-ignore]
        while True:
            try:
                connect(handle, overlapped=True).GetOverlappedResult(True)
                threading.Thread(target=connected, args=(handle,), daemon=True).start()
                handle = instance(False)
            except OSError as exc:
                print(f"clio container: no more connections: {exc}", file=sys.stderr)
                return

    threading.Thread(target=serve, args=(instance(True),), daemon=True).start()


def outside(config: Mapping[str, Any], argv: Sequence[str]) -> int:
    """Run ``argv`` in a container made for it, and return its exit code."""
    windows = _Windows()
    person = windows.person(windows.own_token())
    name = f"{PREFIX}{os.getpid()}.{uuid.uuid4().hex[:12]}"
    sid = _Pointer()
    code = windows.profiles.CreateAppContainerProfile(
        name, name, "A program CLIO runs", None, 0, ct.byref(sid)
    )
    if code:
        raise OSError(f"the container's profile: {code & 0xFFFFFFFF:#x}")
    try:
        setting: dict[str, Any] = {
            "env": {key: os.environ[key] for key in _REPLACED if key in os.environ}
        }
        setting["ports"] = {}
        for port in config.get("ports", ()):
            pipe = rf"\\.\pipe\clio-fence-{uuid.uuid4().hex}"
            serve_port(windows, pipe, package_sid(name), person, port)
            setting["ports"][port] = pipe
        line = list(argv)
        if not config.get("bare"):
            me = [own_python(), "-I", "-S", "-B", os.path.abspath(__file__)]
            line = [*me, "inside", json.dumps(setting), "--", *argv]
        job = _check(windows.kernel.CreateJobObjectW(None, None), "the job")
        limits = _JobLimits(flags=0x2000)  # all in it end when this process does
        done = windows.kernel.SetInformationJobObject(job, 9, ct.byref(limits), ct.sizeof(limits))
        _check(done, "the job's limits")
        child = start(windows, line, name, config["capabilities"], person)
        try:
            _check(windows.kernel.AssignProcessToJobObject(job, child.process), "the job's member")
        except OSError:
            windows.kernel.TerminateProcess(child.process, FAILED)
            raise
        windows.kernel.ResumeThread(child.thread)
        # In steps, so that this process can be interrupted.
        while windows.kernel.WaitForSingleObject(child.process, 500):
            pass
        ended = _Dword()
        windows.kernel.GetExitCodeProcess(child.process, ct.byref(ended))
        return ended.value
    finally:
        windows.profiles.DeleteAppContainerProfile(name)


def remove_profile(name: str) -> None:
    """Remove a container whose launcher was ended before it could."""
    _Windows().profiles.DeleteAppContainerProfile(name)


# ---- inside it --------------------------------------------------------------------------------


def _listen(pipe: str) -> int:
    """Listen on the container's own loopback and send each connection through ``pipe``."""
    from multiprocessing.connection import Client  # noqa: PLC0415

    server = socket.create_server(("127.0.0.1", 0), backlog=64)

    def connected(sock: socket.socket) -> None:
        try:
            link = Client(pipe, family="AF_PIPE")
        except OSError:
            sock.close()
            return
        _carry(link, sock)

    def serve() -> None:
        while True:
            sock, _ = server.accept()
            threading.Thread(target=connected, args=(sock,), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return int(server.getsockname()[1])


def moved(environment: Mapping[str, str], port: int, here: int) -> dict[str, str]:
    """``environment`` with each variable that names CLIO's ``port`` naming ``here``: those of a
    proxy, and the one of CLIO's loopback publisher (``<port>:<token>``)."""
    found = dict(environment)
    for key, value in environment.items():
        if key.lower().endswith("_proxy"):
            found[key] = value.replace(f"127.0.0.1:{port}", f"127.0.0.1:{here}")
        elif key == "CLIO_FENCE_LOOPBACK" and value.startswith(f"{port}:"):
            found[key] = f"{here}:{value.partition(':')[2]}"
    return found


def inside(setting: Mapping[str, Any], argv: Sequence[str]) -> int:
    """Run ``argv`` with the variables CLIO chose and the container's way out."""
    os.environ.update(setting["env"])
    os.environ["CLIO_CONTAINER"] = "1"
    # Python programs ask Windows for these folders by name, which answers with the container's own
    # or not at all: ``platformdirs`` takes them from here.
    for key, name in (("LOCALAPPDATA", "LOCAL_APPDATA"), ("APPDATA", "APPDATA")):
        if value := os.environ.get(key):
            os.environ[f"WIN_PD_OVERRIDE_{name}"] = value
    fitting = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_container_site")
    os.environ["PYTHONPATH"] = os.pathsep.join(
        part for part in (fitting, os.environ.get("PYTHONPATH", "")) if part
    )
    for port, pipe in setting["ports"].items():
        os.environ.update(moved(os.environ, int(port), _listen(pipe)))
    # Each stream is named: a child is otherwise given none. None of them opens the null device.
    child = subprocess.Popen(list(argv), stdin=_stream(0), stdout=_stream(1), stderr=_stream(2))
    while True:
        try:
            return child.wait()
        except KeyboardInterrupt:
            continue


def _stream(fd: int) -> int | None:
    try:
        os.fstat(fd)
    except OSError:
        return None
    return fd


def main(argv: Sequence[str]) -> int:
    run: Callable[[Mapping[str, Any], Sequence[str]], int] = outside
    if argv[:1] == ["inside"]:
        run, argv = inside, argv[1:]
    if len(argv) < 3 or argv[1] != "--":
        print("usage: windows_container_launch.py <json> -- <argv>", file=sys.stderr)
        return FAILED
    try:
        return run(json.loads(argv[0]), argv[2:])
    except OSError as exc:
        print(f"clio container: the program did not start: {exc}", file=sys.stderr)
        return FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
