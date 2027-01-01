"""Where a managed policy comes from, and which place wins.

The operating system's places come first, and only an administrator should be able to write
them: device management (the registry on Windows, managed preferences on macOS), then the
files of one system folder. ``CLIO_MANAGED_POLICY_PATH`` is for a computer that has none of
these: whoever starts CLIO sets it, so it never replaces or hides what an administrator put
there, not even a policy that cannot be read.

Whatever is passed over, cannot be read or can be changed by the person running CLIO is a
:class:`PolicyNotice`, which ``clio doctor``, ``/v1/health`` and ``GET /v1/policy/effective``
report.
"""

from __future__ import annotations

import json
import os
import plistlib
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from clio_schemas.policy_profile import PolicyDeliverySource

VARIABLE = "CLIO_MANAGED_POLICY_PATH"
MACOS_PLIST = Path("/Library/Managed Preferences/ai.iowarp.clio.plist")
WINDOWS_KEY = r"SOFTWARE\Policies\IOWarp\CLIO"


class PolicyNoticeReason(StrEnum):
    """What a person should know about this computer's managed policy."""

    #: ``CLIO_MANAGED_POLICY_PATH`` is set and was not used.
    variable_ignored = "variable_ignored"
    #: Another policy of this computer applies, and this one was not used.
    policy_ignored = "policy_ignored"
    #: A policy is there and could not be read as one, so nothing of it applies.
    policy_not_loaded = "policy_not_loaded"
    #: The person running CLIO can change the policy, so it does not hold them to anything.
    policy_changeable = "policy_changeable"
    #: A person's own setting names something only the administrator names, and was not used.
    setting_ignored = "setting_ignored"
    #: Earlier sign-ins are in plain files, and this computer has no store the rules allow.
    earlier_sign_ins_need_store = "earlier_sign_ins_need_store"
    #: The same, and the encrypted vault they go to is locked.
    earlier_sign_ins_need_unlock = "earlier_sign_ins_need_unlock"
    #: The same, and moving them failed.
    earlier_sign_ins_not_moved = "earlier_sign_ins_not_moved"


@dataclass(frozen=True)
class PolicyNotice:
    """One thing to know about the managed policy.

    Attributes:
        reason: What happened.
        message: The same in a sentence for a person.
        path: The file or place it is about.
    """

    reason: PolicyNoticeReason
    message: str
    path: str

    def to_wire(self) -> dict[str, str]:
        """The notice as the policy route and the doctor report it."""
        return {"reason": self.reason.value, "message": self.message, "path": self.path}


@dataclass(frozen=True)
class PolicySource:
    """One place that holds a policy.

    Attributes:
        delivery: How a policy from here arrived.
        label: The place, as ``source_path`` names it.
        where: The place in words for a person.
        document: The policy as written there, or None when it cannot be read.
        error: Why it cannot be read.
        changeable: The person running CLIO can change it.
        system: It is the operating system's, not the one the variable names.
    """

    delivery: PolicyDeliverySource
    label: str
    where: str
    document: Mapping[str, Any] | None
    error: str = ""
    changeable: bool = False
    system: bool = True


def policy_sources() -> tuple[list[PolicySource], list[PolicyNotice]]:
    """The places that hold a policy now, the one that wins first, and what was passed over."""
    found = [*_device_management(), *_system_files()]
    named = (os.environ.get(VARIABLE) or "").strip()
    if not named:
        return found, []
    if not found:
        return [_file_source(Path(named), changeable=False, system=False)], []
    message = (
        f"{VARIABLE} names {named}. It was ignored, because this computer has a managed "
        f"policy in {found[0].where}."
    )
    return found, [PolicyNotice(PolicyNoticeReason.variable_ignored, message, named)]


def what_is_wrong(error: Exception) -> str:
    """Why a policy cannot be used, in one line without a full stop."""
    if isinstance(error, yaml.MarkedYAMLError):
        line = f" in line {error.problem_mark.line + 1}" if error.problem_mark else ""
        return f"it is not valid YAML{line}: {error.problem or error.context}"
    if isinstance(error, json.JSONDecodeError):
        return f"it is not valid JSON in line {error.lineno}: {error.msg}"
    if isinstance(error, OSError):
        return f"it cannot be read: {error.strerror or error}"
    problems = getattr(error, "errors", None)
    if callable(problems):  # a value the policy's schema does not have
        rows = [f"{'.'.join(str(part) for part in row['loc'])}: {row['msg']}" for row in problems()]
        more = f", and {len(rows) - 3} more" if len(rows) > 3 else ""
        return "; ".join(rows[:3]) + more
    return " ".join(str(error).split()).rstrip(".")


def system_policy_files() -> list[Path]:
    """The files of this system's policy folder, in the order they are read."""
    if sys.platform == "win32":
        base = _windows_program_data() / "IOWarp" / "CLIO"
    elif sys.platform == "darwin":
        base = Path("/Library/Application Support/IOWarp/CLIO")
    else:
        base = Path("/etc/clio-agent")
    return [base / "policy.yaml", base / "policy.yml", base / "policy.json"]


def _system_files() -> list[PolicySource]:
    """The system folder's policies, the files this person cannot change before the others.

    A person who can add files to the folder, as everybody can in a new folder of Windows'
    ``ProgramData``, could otherwise put ``policy.yaml`` in front of an administrator's
    ``policy.json``.
    """
    there = [path for path in system_policy_files() if _is_there(path)]
    return [
        _file_source(path, changeable=changeable_by_this_person(path))
        for path in sorted(there, key=_file_changeable)
    ]


def _is_there(path: Path) -> bool:
    """Whether a file is at ``path``, also one this person may not read or a broken link."""
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except FileNotFoundError:
        return path.is_symlink()
    except NotADirectoryError:
        return False
    except OSError:
        return True


def _file_source(path: Path, *, changeable: bool, system: bool = True) -> PolicySource:
    """Read a YAML or JSON policy file."""
    document, error = None, ""
    try:
        document = _read_file(path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        error = what_is_wrong(exc)
    return PolicySource("system_file", str(path), str(path), document, error, changeable, system)


def _read_file(path: Path) -> Mapping[str, Any]:
    text = path.read_text(encoding="utf-8")
    parsed = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    return _mapping(parsed)


def _mapping(parsed: Any) -> Mapping[str, Any]:
    if not isinstance(parsed, Mapping) or not parsed:
        raise ValueError("the policy is not a set of named values")
    return parsed


def _device_management() -> list[PolicySource]:
    """The policy device management put on this computer, if any."""
    if sys.platform == "win32":
        return _windows_registry()
    if sys.platform == "darwin" and _is_there(MACOS_PLIST):
        document, error = None, ""
        try:
            parsed = plistlib.loads(MACOS_PLIST.read_bytes())
            # The profile the policy wizard writes carries the policy as one JSON text.
            if isinstance(parsed, Mapping) and isinstance(parsed.get("PolicyJson"), str):
                parsed = json.loads(parsed["PolicyJson"])
            document = _mapping(parsed)
        except (OSError, ValueError, plistlib.InvalidFileException) as exc:
            error = what_is_wrong(exc)
        changeable = changeable_by_this_person(MACOS_PLIST)
        where = f"its managed preferences ({MACOS_PLIST})"
        return [PolicySource("os_mdm", "os_mdm", where, document, error, changeable)]
    return []


def _windows_registry() -> list[PolicySource]:
    """The policy under ``HKEY_LOCAL_MACHINE``, which only an administrator can write."""
    if sys.platform != "win32":
        return []
    import winreg  # noqa: PLC0415

    where = f"its registry (HKEY_LOCAL_MACHINE\\{WINDOWS_KEY})"
    values: dict[str, Any] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, WINDOWS_KEY) as key:
            for index in range(winreg.QueryInfoKey(key)[1]):
                name, value, _kind = winreg.EnumValue(key, index)
                values[str(name)] = value
    except FileNotFoundError:
        return []
    except OSError as exc:
        return [PolicySource("os_mdm", "os_mdm", where, None, what_is_wrong(exc))]
    if not values:
        return []
    document: Mapping[str, Any] | None = None
    error, changeable = "", False
    try:
        if "PolicyJson" in values:
            document = _mapping(json.loads(str(values["PolicyJson"])))
        elif "PolicyPath" in values:
            path = Path(str(values["PolicyPath"]))
            changeable = changeable_by_this_person(path)
            document = _read_file(path)
        else:
            document = {"locked": values}
    except (OSError, ValueError, yaml.YAMLError) as exc:
        error = what_is_wrong(exc)
    return [PolicySource("os_mdm", "os_mdm", where, document, error, changeable)]


def changeable_by_this_person(path: Path) -> bool:
    """Whether the person running CLIO can change, replace or go round the file at ``path``.

    True when they own the file or a folder above it, or may write the file, its folder, or
    a folder above that lets them replace what is in it. An administrator can always change
    it, so for one this is False: the question is whether the policy holds somebody else.
    """
    if _file_changeable(path):
        return True
    if sys.platform == "win32":
        # FILE_DELETE_CHILD means something on a folder only.
        return _windows_allows(path.parent, (*_WINDOWS_RIGHTS, 0x0040))
    folders = {path.absolute().parent, path.resolve().parent}
    above = {higher for folder in folders for higher in folder.parents} - folders
    return any(_posix_changeable(folder) for folder in folders) or any(
        # In a sticky folder (/tmp) nobody replaces what somebody else owns.
        _posix_changeable(folder, sticky_holds=True)
        for folder in above
    )


def _file_changeable(path: Path) -> bool:
    """Whether the person running CLIO can change the file itself."""
    if sys.platform == "win32":
        return _windows_allows(path, _WINDOWS_RIGHTS)
    return _posix_changeable(path)


def _posix_changeable(place: Path, *, sticky_holds: bool = False) -> bool:
    """Whether this person owns ``place`` or may write it (False for an administrator)."""
    if sys.platform == "win32" or os.geteuid() == 0:
        return False
    try:
        facts = place.stat()
    except OSError:
        return False
    if facts.st_uid == os.geteuid():
        return True
    return os.access(place, os.W_OK) and not (sticky_holds and facts.st_mode & stat.S_ISVTX)


#: FILE_WRITE_DATA (on a folder FILE_ADD_FILE), DELETE, WRITE_DAC and WRITE_OWNER.
_WINDOWS_RIGHTS = (0x0002, 0x00010000, 0x00040000, 0x00080000)


def _windows_allows(place: Path, rights: tuple[int, ...]) -> bool:
    """Ask Windows whether this person has one of ``rights`` (False for an administrator)."""
    if sys.platform != "win32":
        return False
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as wt  # noqa: PLC0415

    if ctypes.windll.shell32.IsUserAnAdmin():
        return False
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [
        wt.LPCWSTR,
        wt.DWORD,
        wt.DWORD,
        ctypes.c_void_p,
        wt.DWORD,
        wt.DWORD,
        ctypes.c_void_p,
    ]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    for right in rights:
        # Opening with a right changes nothing: share all, OPEN_EXISTING, and
        # FILE_FLAG_BACKUP_SEMANTICS, which a folder needs.
        handle = k32.CreateFileW(str(place), right, 0x7, None, 3, 0x02000000, None)
        if handle is not None and handle != ctypes.c_void_p(-1).value:
            k32.CloseHandle(handle)
            return True
    return False


def _windows_program_data() -> Path:
    """Windows' own ``ProgramData`` folder.

    Not the variable of that name: whoever starts CLIO can set it, and would move the folder
    the policy is read from.
    """
    if sys.platform != "win32":
        raise OSError("ProgramData is a folder of Windows")
    import ctypes  # noqa: PLC0415
    import winreg  # noqa: PLC0415

    buffer = ctypes.create_unicode_buffer(260)
    ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buffer, len(buffer))
    drive = Path(buffer.value).drive or "C:"
    profiles = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, profiles) as key:
            written = str(winreg.QueryValueEx(key, "ProgramData")[0])
    except FileNotFoundError:
        written = r"%SystemDrive%\ProgramData"
    head, _, rest = written.partition("\\")
    return Path((drive if head.casefold() == "%systemdrive%" else head) + "\\" + rest)


__all__ = [
    "PolicyNotice",
    "PolicyNoticeReason",
    "PolicySource",
    "changeable_by_this_person",
    "policy_sources",
    "system_policy_files",
    "what_is_wrong",
]
