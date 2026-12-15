"""Cross-platform private file/directory enforcement (Windows NTFS DACL + POSIX 0700/0600).

On Windows, ``os.chmod(..., 0o600)`` only toggles the DOS read-only bit and leaves
inherited NTFS ACLs intact (so homes on non-profile drives like ``D:\\`` remain
readable by ``BUILTIN\\Users`` / ``Authenticated Users``). This module applies a
protected NTFS DACL granting Full Control strictly to the current Windows user SID
and ``NT AUTHORITY\\SYSTEM`` via pure ``ctypes`` Win32 calls — no subprocesses.

On POSIX, ``restrict_to_current_user`` is a no-op and ``ensure_private_*`` /
``read_private_text`` / ``write_private_text`` enforce ``0700``/``0600`` and refuse
symlinks via ``O_NOFOLLOW``.
"""

from __future__ import annotations

import ctypes
import logging
import os
import stat
import sys
from pathlib import Path

from clio_agent.platform_paths import atomic_write_text, win_extended_path

logger = logging.getLogger(__name__)

__all__ = [
    "ensure_private_dir",
    "ensure_private_file",
    "read_private_text",
    "restrict_to_current_user",
    "write_private_text",
]

_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_SDDL_REVISION_1 = 1
_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_ERROR_INSUFFICIENT_BUFFER = 122

_cached_user_sid: str | None = None


def _current_windows_user_sid() -> str:
    """Return the string SID (e.g. ``S-1-5-21-...``) of the current process token user."""
    if sys.platform != "win32":
        raise OSError("_current_windows_user_sid is only supported on Windows")

    global _cached_user_sid
    if _cached_user_sid is not None:
        return _cached_user_sid

    from ctypes import wintypes  # noqa: PLC0415

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL

    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.OpenProcessToken.restype = wintypes.BOOL

    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL

    advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.LPWSTR),
    ]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)
    ):
        err = ctypes.get_last_error()
        raise ctypes.WinError(err)

    sid_ptr = wintypes.LPWSTR()
    try:
        needed = wintypes.DWORD(0)
        advapi32.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(needed))
        err = ctypes.get_last_error()
        if err != _ERROR_INSUFFICIENT_BUFFER or needed.value == 0:
            raise ctypes.WinError(err)

        buf = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(
            token, _TOKEN_USER, buf, needed.value, ctypes.byref(needed)
        ):
            raise ctypes.WinError(ctypes.get_last_error())

        # TOKEN_USER starts with SID_AND_ATTRIBUTES { PSID Sid; DWORD Attributes; }.
        user_sid = ctypes.c_void_p.from_buffer_copy(buf.raw[: ctypes.sizeof(ctypes.c_void_p)])
        if not advapi32.ConvertSidToStringSidW(user_sid, ctypes.byref(sid_ptr)):
            raise ctypes.WinError(ctypes.get_last_error())

        sid_text = sid_ptr.value
        if not sid_text:
            raise OSError("ConvertSidToStringSidW returned an empty SID")
        _cached_user_sid = sid_text
        return sid_text
    finally:
        if sid_ptr.value:
            kernel32.LocalFree(sid_ptr)
        kernel32.CloseHandle(token)


def restrict_to_current_user(path: str | Path) -> None:
    """Apply a protected NTFS DACL granting Full Control only to current user + SYSTEM.

    No-op on non-Windows platforms. On Windows, strips inherited ACEs (such as
    ``BUILTIN\\Users`` or ``Authenticated Users`` on ``D:\\``) via
    ``SetNamedSecurityInfoW`` with ``PROTECTED_DACL_SECURITY_INFORMATION``.
    """
    if sys.platform != "win32":
        return

    target = Path(path)
    if not target.exists():
        return

    from ctypes import wintypes  # noqa: PLC0415

    sid = _current_windows_user_sid()
    ace_flags = "OICI" if target.is_dir() else ""
    sddl = f"D:P(A;{ace_flags};FA;;;SY)(A;{ace_flags};FA;;;{sid})"

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL

    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    ]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL

    advapi32.GetSecurityDescriptorDacl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.BOOL),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.BOOL),
    ]
    advapi32.GetSecurityDescriptorDacl.restype = wintypes.BOOL

    advapi32.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD

    sd_ptr = ctypes.c_void_p()
    sd_size = wintypes.ULONG(0)
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, _SDDL_REVISION_1, ctypes.byref(sd_ptr), ctypes.byref(sd_size)
    ):
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        dacl_present = wintypes.BOOL(0)
        dacl_ptr = ctypes.c_void_p()
        dacl_defaulted = wintypes.BOOL(0)
        if not advapi32.GetSecurityDescriptorDacl(
            sd_ptr,
            ctypes.byref(dacl_present),
            ctypes.byref(dacl_ptr),
            ctypes.byref(dacl_defaulted),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if not dacl_present.value or not dacl_ptr.value:
            raise OSError("Generated security descriptor contained no DACL")

        win_path = win_extended_path(target.resolve())
        status = advapi32.SetNamedSecurityInfoW(
            win_path,
            _SE_FILE_OBJECT,
            _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION,
            None,
            None,
            dacl_ptr,
            None,
        )
        if status != 0:
            raise ctypes.WinError(status)
    finally:
        if sd_ptr.value:
            kernel32.LocalFree(sd_ptr)


def ensure_private_dir(path: Path) -> Path:
    """Create ``path`` if needed and enforce owner-only permissions (0700 / NTFS DACL)."""
    if path.is_symlink():
        raise PermissionError(f"Refusing symlink for private directory: {path}")
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        restrict_to_current_user(path)
    else:
        os.chmod(path, 0o700)
    return path


def ensure_private_file(path: Path) -> Path:
    """Enforce owner-only permissions on an existing file and refuse symlinks."""
    if path.is_symlink():
        raise PermissionError(f"Refusing symlink for private file: {path}")
    if not path.exists():
        return path
    if sys.platform == "win32":
        restrict_to_current_user(path)
    else:
        os.chmod(path, 0o600)
    return path


def read_private_text(path: Path) -> str:
    """Read a UTF-8 private file, refusing symlinks via ``O_NOFOLLOW`` on POSIX."""
    if path.is_symlink():
        raise PermissionError(f"Refusing symlink for private file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(win_extended_path(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PermissionError(f"Refusing non-regular file for private read: {path}")
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "rb") as handle:
        return handle.read().decode("utf-8")


def write_private_text(path: Path, text: str) -> None:
    """Atomically write ``text`` to ``path`` with 0600 + Windows user-only DACL."""
    ensure_private_dir(path.parent)
    if path.is_symlink():
        raise PermissionError(f"Refusing symlink for private file: {path}")
    atomic_write_text(path, text, file_mode=0o600)
    ensure_private_file(path)
