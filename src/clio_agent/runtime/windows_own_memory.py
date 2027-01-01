"""CLIO's own processes, closed to the commands it runs under Windows' sandbox accounts.

Windows gives a program started under another account the logon session of whoever started it,
and lets that session read the memory of an ordinary program, and end it. So a command of the
agent, under either sandbox account, could read the keys a running CLIO holds (measured on
Windows Server 2025). CLIO takes the session off the access list of its own process, of the
launchers that started it, and of everything it starts from then on: what a process makes gets
the list in its access token, and its children inherit that token.

The person's own programs still open CLIO, as they always could. What they start themselves, a
browser or a password manager, CLIO cannot close, and a command can still read it.

What was done is read back and kept with the sandbox's state as ``own_memory``.
:func:`clio_agent.runtime.sandbox_memory_proof.prove_memory` has a fenced program try it.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

#: Where the sandbox's state keeps it. Absent on a fence whose programs never had the session.
KEY = "own_memory"
#: What the sandbox's status row says where it is open.
OPEN_NOTE = (
    "On this computer the agent's commands can read the memory of the running CLIO, with the keys "
    "it holds: closing it failed."
)


class OwnMemory(StrEnum):
    """Whether a command the agent runs can open CLIO's own processes."""

    closed = "own_memory_closed"
    open = "own_memory_open"


@dataclass(frozen=True)
class OwnMemoryState:
    """What closing CLIO's own processes came to: read back from Windows, not assumed."""

    state: OwnMemory
    processes: tuple[int, ...] = ()
    #: The access lists of ``processes`` and of what this process starts, as Windows has them.
    lists: tuple[str, ...] = ()
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": str(self.state),
            "processes": list(self.processes),
            "lists": list(self.lists),
            "detail": self.detail,
        }


class Windows(Protocol):
    """What this module asks of Windows."""

    def sids(self) -> tuple[str, str]:
        """The person's SID and that of their logon session."""

    def close(self, pid: int, sddl: str) -> None:
        """Set the access list of a running process."""

    def close_what_starts(self, sddl: str) -> None:
        """Set the access list of everything this process makes from now on."""

    def lists(self, pids: Sequence[int]) -> list[str]:
        """The access lists of those processes and of what this one makes, as they are now."""


def close_own_memory(windows: Windows | None = None) -> OwnMemoryState:
    """Close this process, its launchers and what it starts to the logon session."""

    return _set(windows, session_rights="")


def open_as_signed_in(windows: Windows | None = None) -> OwnMemoryState:
    """Give this process and its launchers the list a sign-in gives a person's programs: the
    logon session reads. For the proof, whose programs would inherit CLIO's closed one."""

    return _set(windows, session_rights="GXGR")


def _set(windows: Windows | None, *, session_rights: str) -> OwnMemoryState:
    pids, lists = (os.getpid(), *_launchers()), list[str]()
    try:
        api = windows or _Native()
        user, session = api.sids()
        more = f"(A;;{session_rights};;;{session})" if session_rights else ""
        wanted = f"(A;;GA;;;{user})(A;;GA;;;SY){more}"
        api.close_what_starts(f"D:{wanted}")
        # A process's own list has the rights spelled out, as Windows shows them.
        spelled = wanted.replace("GA", "0x1fffff").replace("GXGR", "0x121411")
        for pid in pids:
            api.close(pid, f"D:P{spelled}")
        lists = api.lists(pids)
        detail = "the logon session is still listed" if any(session in t for t in lists) else ""
    except OSError as exc:
        detail = str(exc)
    if detail and not session_rights:
        logger.warning("sandbox own memory not closed reason=%s: %s", OwnMemory.open, detail)
    state = OwnMemory.open if detail else OwnMemory.closed
    return OwnMemoryState(state, pids, tuple(lists), detail)


def is_open(details: Mapping[str, Any]) -> bool:
    """Whether a fence with these ``details`` leaves CLIO's own memory open to its programs."""

    found = details.get(KEY)
    return isinstance(found, dict) and found.get("state") == OwnMemory.open


def _launchers() -> tuple[int, ...]:
    """The processes above this one that only start it: ``clio-agent.exe`` and the environment's
    ``python.exe`` keep the variables they were given, keys included."""

    import psutil  # noqa: PLC0415 - only where the fence has accounts

    found: list[int] = []
    try:
        for process in psutil.Process().parents():
            program = Path(os.path.normcase(process.exe()))
            if not program.is_relative_to(os.path.normcase(sys.prefix)):
                break
            found.append(process.pid)
    except (psutil.Error, OSError) as exc:
        logger.info("sandbox launchers not listed: %s", exc)
    return tuple(found)


class _Native:
    """:class:`Windows` by its own functions."""

    _ct: Any
    _wt: Any
    _kernel: Any
    _security: Any
    _token: Any

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("not Windows")
        import ctypes as ct  # noqa: PLC0415
        from ctypes import wintypes as wt  # noqa: PLC0415

        pointer, handle = ct.c_void_p, wt.HANDLE
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        security = ct.WinDLL("advapi32", use_last_error=True)
        kernel.GetCurrentProcess.restype = handle
        kernel.OpenProcess.restype = handle
        kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel.CloseHandle.argtypes = [handle]
        kernel.LocalFree.argtypes = [pointer]
        for name, arguments in {
            "OpenProcessToken": [handle, wt.DWORD, pointer],
            "GetTokenInformation": [handle, ct.c_int, pointer, wt.DWORD, pointer],
            "SetTokenInformation": [handle, ct.c_int, pointer, wt.DWORD],
            "ConvertSidToStringSidW": [pointer, pointer],
            "ConvertStringSecurityDescriptorToSecurityDescriptorW": [
                *(wt.LPCWSTR, wt.DWORD, pointer, pointer),
            ],
            "ConvertSecurityDescriptorToStringSecurityDescriptorW": [
                *(pointer, wt.DWORD, wt.DWORD, pointer, pointer),
            ],
            "GetSecurityDescriptorDacl": [pointer, pointer, pointer, pointer],
            "SetSecurityDescriptorDacl": [pointer, wt.BOOL, pointer, wt.BOOL],
            "InitializeSecurityDescriptor": [pointer, wt.DWORD],
            "GetKernelObjectSecurity": [handle, wt.DWORD, pointer, wt.DWORD, pointer],
            "SetKernelObjectSecurity": [handle, wt.DWORD, pointer],
        }.items():
            getattr(security, name).argtypes = arguments
        self._ct, self._wt, self._kernel, self._security = ct, wt, kernel, security
        # It is asked about itself, and may change what it makes.
        self._token = handle()
        rights = 0x0008 | 0x0080  # TOKEN_QUERY, TOKEN_ADJUST_DEFAULT
        self._check(
            security.OpenProcessToken(kernel.GetCurrentProcess(), rights, ct.byref(self._token)),
            "this process's token",
        )

    def _check(self, done: Any, what: str) -> Any:
        if not done:
            if sys.platform == "win32":
                code = self._ct.get_last_error()
                raise OSError(0, f"{what}: {self._ct.FormatError(code)}", None, code)
            raise OSError(what)
        return done

    def _told(self, kind: int) -> Any:
        """What the token says of ``kind``, in a buffer that its pointers point into."""
        need = self._wt.DWORD()
        ask = self._security.GetTokenInformation
        ask(self._token, kind, None, 0, self._ct.byref(need))
        buffer = self._ct.create_string_buffer(max(need.value, 8))
        got = ask(self._token, kind, buffer, len(buffer), self._ct.byref(need))
        self._check(got, f"the token's information {kind}")
        return buffer

    def sids(self) -> tuple[str, str]:
        # TOKEN_USER is one SID; TOKEN_GROUPS has the count first, then the SIDs.
        return self._sid(self._told(1), 0), self._sid(self._told(28), 8)

    def _sid(self, buffer: Any, offset: int) -> str:
        text = self._wt.LPWSTR()
        sid = self._ct.c_void_p.from_buffer(buffer, offset)
        self._check(self._security.ConvertSidToStringSidW(sid, self._ct.byref(text)), "a SID")
        try:
            return str(text.value)
        finally:
            self._kernel.LocalFree(text)

    def _descriptor(self, sddl: str) -> Any:
        found = self._ct.c_void_p()
        convert = self._security.ConvertStringSecurityDescriptorToSecurityDescriptorW
        self._check(convert(sddl, 1, self._ct.byref(found), None), f"the access list {sddl}")
        return found

    def _process(self, pid: int, rights: int) -> Any:
        return self._check(self._kernel.OpenProcess(rights, False, pid), f"process {pid}")

    def close(self, pid: int, sddl: str) -> None:
        process, descriptor = self._process(pid, 0x40000), self._descriptor(sddl)  # WRITE_DAC
        try:
            done = self._security.SetKernelObjectSecurity(process, 4, descriptor)
            self._check(done, f"closing process {pid}")
        finally:
            self._kernel.LocalFree(descriptor)
            self._kernel.CloseHandle(process)

    def close_what_starts(self, sddl: str) -> None:
        ct = self._ct
        descriptor = self._descriptor(sddl)
        try:
            present, acl, default = self._wt.BOOL(), ct.c_void_p(), self._wt.BOOL()
            got = self._security.GetSecurityDescriptorDacl(
                descriptor, ct.byref(present), ct.byref(acl), ct.byref(default)
            )
            self._check(got, "the access list")
            done = self._security.SetTokenInformation(
                self._token,
                6,
                ct.byref(acl),
                ct.sizeof(acl),  # TokenDefaultDacl
            )
            self._check(done, "the access list of what this process starts")
        finally:
            self._kernel.LocalFree(descriptor)

    def lists(self, pids: Sequence[int]) -> list[str]:
        ct = self._ct
        found = []
        for pid in pids:
            process, need = self._process(pid, 0x20000), self._wt.DWORD()  # READ_CONTROL
            parts = 0x4 | 0x10  # its list and its integrity
            try:
                ask = self._security.GetKernelObjectSecurity
                ask(process, parts, None, 0, ct.byref(need))
                buffer = ct.create_string_buffer(max(need.value, 8))
                got = ask(process, parts, buffer, len(buffer), ct.byref(need))
                self._check(got, f"the access list of process {pid}")
                found.append(self._text(buffer, parts))
            finally:
                self._kernel.CloseHandle(process)
        made, holder = self._told(6), ct.create_string_buffer(64)  # a SECURITY_DESCRIPTOR
        self._check(self._security.InitializeSecurityDescriptor(holder, 1), "a descriptor")
        acl = ct.c_void_p.from_buffer(made, 0)
        done = self._security.SetSecurityDescriptorDacl(holder, True, acl, False)
        self._check(done, "the list of what this process starts")
        return [*found, self._text(holder)]

    def _text(self, descriptor: Any, parts: int = 0x4) -> str:
        text = self._wt.LPWSTR()
        convert = self._security.ConvertSecurityDescriptorToStringSecurityDescriptorW
        done = convert(descriptor, 1, parts, self._ct.byref(text), None)
        self._check(done, "an access list's text")
        try:
            return str(text.value)
        finally:
            self._kernel.LocalFree(text)


__all__ = [
    "KEY",
    "OPEN_NOTE",
    "OwnMemory",
    "OwnMemoryState",
    "Windows",
    "close_own_memory",
    "is_open",
    "open_as_signed_in",
]
