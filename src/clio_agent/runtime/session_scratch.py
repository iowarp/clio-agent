"""Per-session scratch folders (TD56): ``<scratch root>/<machine name>/<session id>``.

Every other scratch place is shared: the platform temp dir by every session on the
machine, ``<workspace>/.tmp`` by every session of a workspace, and the allowed roots by
everything. A session's own scratch folder is in its write roots
(:func:`clio_agent.tools.file_policy._with_active_workspace`), is the shell's and the
``run_code`` kernel's ``TMPDIR``
(:func:`clio_agent.runtime.execution_environment.shell_environment`), and is named in the
runtime context of its prompt (:mod:`clio_agent.gact.agents.composition`).

The machine name keeps hosts apart when the root sits on a file system shared by several
nodes (NFS on HPC). A child session has its own id and so its own folder; nothing is
shared by default.

Lifecycle: created when the session first needs it (its shell or kernel environment), removed
when the session is deleted (:func:`remove_session_scratch`), and otherwise swept
:func:`retention_days` after the session's last activity (:func:`sweep`, at server start).
Each removal is recorded with a typed reason.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import socket
import stat
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from clio_agent import conf, paths
from clio_agent.runtime import trace

logger = logging.getLogger(__name__)

#: Typed reason: a session's scratch folder was removed.
REMOVED_REASON = "session_scratch_removed"
#: Typed reason: a session's scratch folder could not be removed.
REMOVE_FAILED_REASON = "session_scratch_remove_failed"
#: Typed reason: a session's scratch folder could not be created.
CREATE_FAILED_REASON = "session_scratch_create_failed"
#: Typed reason: a session's publishable view-output folder could not be created.
PUBLISH_CREATE_FAILED_REASON = "session_scratch_publish_create_failed"
#: Explicit per-session subdirectory for generated files meant for viewer export.
PUBLISH_SUBDIR = "publish"
#: Typed reason: a session id is not a single safe path segment; no folder is named.
UNSAFE_ID_REASON = "session_scratch_unsafe_session_id"
#: Typed reason: the machine name sanitized to nothing; the stand-in segment is used.
MACHINE_NAME_EMPTY_REASON = "session_scratch_machine_name_empty"
#: Typed reason: a fenced stand-in kept a private Windows ACL that cuts off the fence's grants.
INHERIT_FAILED_REASON = "session_scratch_inherit_failed"
#: Typed reason: a short root whose folder is gone (a deleted home or session) was removed.
ORPHAN_REMOVED_REASON = "session_scratch_short_root_orphan_removed"

#: ``why`` values for :func:`remove_session_scratch`.
WHY_SESSION_DELETED = "session_deleted"
WHY_SESSION_GONE = "session_gone"
WHY_RETENTION = "retention_expired"

_SESSION_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_UNSAFE_MACHINE_CHARS = re.compile(r"[^A-Za-z0-9_.-]+")
_MACHINE_SEGMENT_CHARS = 64
_MACHINE_STAND_IN = "host"
_FOLDER_MODE = 0o700
_SECONDS_PER_DAY = 86400.0


def machine_name() -> str:
    """This host's name as one path segment (``paths.machine_name`` / ``CLIO_MACHINE_NAME``)."""

    raw = conf.resolve(
        "paths.machine_name", env="CLIO_MACHINE_NAME", default=socket.gethostname(), cast=str
    )
    name = _UNSAFE_MACHINE_CHARS.sub("_", str(raw or "").strip()).lstrip(".")
    name = name[:_MACHINE_SEGMENT_CHARS]
    if not name:
        trace.event("SCRATCH", "%s raw=%r", MACHINE_NAME_EMPTY_REASON, raw)
        return _MACHINE_STAND_IN
    return name


@functools.cache
def _default_scratch_root() -> Path:
    """``<user state dir>/scratch``, resolved once: it is on every file-policy check."""

    return paths.user_state_dir() / "scratch"


def scratch_root() -> Path:
    """The root of every machine's scratch folders (``paths.scratch_root``)."""

    raw = conf.resolve("paths.scratch_root", env="CLIO_SCRATCH_ROOT", default="", cast=str)
    return Path(str(raw)).expanduser() if raw else _default_scratch_root()


def retention_days() -> float:
    """Days a session's scratch folder outlives the session's last activity."""

    return conf.resolve(
        "paths.scratch_retention_days",
        env="CLIO_SCRATCH_RETENTION_DAYS",
        default=7.0,
        cast=conf.as_float,
    )


def allow_system_temp() -> bool:
    """Whether the platform temp dir stays in the write roots (``paths.allow_system_temp``)."""

    return conf.resolve(
        "paths.allow_system_temp", env="CLIO_ALLOW_SYSTEM_TEMP", default=True, cast=conf.as_bool
    )


def system_temp_roots() -> tuple[Path, ...]:
    """The platform temp dir as a write root, or nothing when ``paths.allow_system_temp`` is off."""

    return (Path(tempfile.gettempdir()),) if allow_system_temp() else ()


def machine_dir() -> Path:
    """This machine's folder under :func:`scratch_root`."""

    return scratch_root() / machine_name()


def _safe_session_id(session_id: str | None) -> str:
    sid = (session_id or "").strip()
    return sid if _SESSION_SEGMENT.fullmatch(sid) else ""


def session_scratch_dir(session_id: str | None, *, create: bool = True) -> Path | None:
    """``<root>/<machine>/<session id>`` (this user's, :func:`_make_folder`), ``None`` for an unsafe or empty id.

    With ``create`` the folder is made when missing; a failure to make it is recorded
    (:data:`CREATE_FAILED_REASON`) and returns ``None``, so callers keep their
    workspace scratch instead of naming a folder that does not exist.
    """

    sid = _safe_session_id(session_id)
    if not sid:
        if (session_id or "").strip():
            trace.event("SCRATCH", "%s session=%r", UNSAFE_ID_REASON, session_id)
        return None
    folder = machine_dir() / sid
    if not create:
        return folder.resolve()
    try:
        _make_folder(folder, fenced=True)
        if _host_os() != "windows":
            folder.chmod(_FOLDER_MODE)  # mkdir's mode is masked by the umask
    except OSError as exc:
        logger.warning(
            "session scratch not created reason=%s session=%s path=%s error=%r",
            CREATE_FAILED_REASON,
            sid,
            folder,
            exc,
        )
        trace.event("SCRATCH", "%s session=%s path=%s", CREATE_FAILED_REASON, sid, folder)
        return None
    return folder.resolve()


def active_session() -> str:
    """The session that owns the current turn or tool call, or ``""``."""

    from clio_agent.gact import context as gact_context  # noqa: PLC0415 - keep runtime a leaf

    return gact_context.active_session_id() or gact_context.active_tool_session_id()


def active_scratch_dir(*, create: bool = False) -> Path | None:
    """The active session's scratch folder, or ``None`` off-session."""

    sid = active_session()
    return session_scratch_dir(sid, create=create) if sid else None


def _is_link(path: Path) -> bool:
    """True when ``path`` itself is a symlink or Windows junction."""

    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(is_junction()) if callable(is_junction) else False
    except OSError:
        return True


def _has_link_below(root: Path, candidate: Path) -> bool:
    """True when ``candidate`` or any parent strictly below ``root`` is a link."""

    resolved_root = root.resolve(strict=False)
    cur = candidate
    while True:
        try:
            if cur.resolve(strict=False) == resolved_root:
                return False
        except OSError:
            return True
        if _is_link(cur):
            return True
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent


def session_publish_dir(session_id: str | None, *, create: bool = True) -> Path | None:
    """Explicit per-session folder for generated files meant to be exported to viewers.

    Sits inside the session's own scratch folder (already writable under a read-only Plan
    fence without expanding write roots), while remaining strictly separate from private
    scratch files and service handoffs in the scratch root.
    """

    scratch = session_scratch_dir(session_id, create=create)
    if scratch is None:
        return None
    folder = scratch / PUBLISH_SUBDIR
    if not create:
        return folder.resolve(strict=False)
    if _is_link(folder):
        trace.event(
            "SCRATCH",
            "%s session=%s path=%s link=true",
            PUBLISH_CREATE_FAILED_REASON,
            session_id,
            folder,
        )
        return None
    try:
        _make_folder(folder, fenced=True)
        if _host_os() != "windows":
            folder.chmod(_FOLDER_MODE)
    except OSError as exc:
        logger.warning(
            "session publish folder not created reason=%s session=%s path=%s error=%r",
            PUBLISH_CREATE_FAILED_REASON,
            session_id,
            folder,
            exc,
        )
        trace.event(
            "SCRATCH", "%s session=%s path=%s", PUBLISH_CREATE_FAILED_REASON, session_id, folder
        )
        return None
    return folder.resolve()


def resolve_session_publish_file(session_id: str | None, candidate: Path) -> Path | None:
    """Resolve an existing regular file strictly inside ``session_id``'s publish folder.

    Returns ``None`` for private scratch files outside ``publish/``, other sessions'
    folders, missing files, directories, symlinks/junctions inside ``publish/``, or any
    path escape.
    """

    from clio_agent.platform_paths import path_is_within  # noqa: PLC0415

    publish_root = session_publish_dir(session_id, create=False)
    if publish_root is None or not publish_root.is_dir() or _is_link(publish_root):
        return None
    expanded = candidate.expanduser()
    if _is_link(expanded):
        return None
    try:
        resolved = expanded.resolve(strict=True)
    except OSError:
        return None
    if resolved == publish_root or not path_is_within(resolved, publish_root):
        return None
    if _has_link_below(publish_root, expanded):
        return None
    return resolved if resolved.is_file() else None


def is_in_session_scratch(session_id: str | None, candidate: Path) -> bool:
    """True when ``candidate`` resolves inside ``session_id``'s scratch folder."""

    from clio_agent.platform_paths import path_is_within  # noqa: PLC0415

    scratch = session_scratch_dir(session_id, create=False)
    if scratch is None:
        return False
    try:
        resolved = candidate.expanduser().resolve(strict=False)
    except OSError:
        return False
    return path_is_within(resolved, scratch)


SOCKET_LIMIT = "socket"
PATH_LIMIT = "path"
SHEBANG_LIMIT = "shebang"
#: Each OS's limits. ``socket``: ``sun_path`` is 108 bytes on Linux and Windows and 104 on
#: macOS and the BSDs. ``path``: a DLL load stops at MAX_PATH (260) on Windows without
#: long-path support, ``dlopen`` at PATH_MAX (1024 on macOS, 4096 on Linux). ``shebang``:
#: the kernel reads a ``#!`` line into a fixed buffer (512 bytes on macOS, 256 on Linux 5.1+,
#: 128 before it); a longer interpreter path makes execve fail with ENOEXEC, and glibc then
#: runs the Python entry point with ``/bin/sh``. Windows has no shebang (uv writes .exe
#: launchers).
_OS_LIMITS: dict[str, dict[str, int]] = {
    "windows": {SOCKET_LIMIT: 108, PATH_LIMIT: 260},
    "darwin": {SOCKET_LIMIT: 104, PATH_LIMIT: 1024, SHEBANG_LIMIT: 512},
    "linux": {SOCKET_LIMIT: 108, PATH_LIMIT: 4096, SHEBANG_LIMIT: 256},
    "posix": {SOCKET_LIMIT: 104, PATH_LIMIT: 1024, SHEBANG_LIMIT: 256},
}
_LINUX_OLD_SHEBANG = 128
#: A link: files and sockets made through it stay in the folder it leads to (a symlink on
#: POSIX, a junction on Windows, which an AF_UNIX bind follows as well).
LINK = "link"
#: A real folder of its own: needed where the loader resolves a link (Windows DLLs find
#: their dependencies by real path) or a tool canonicalizes it.
STAND_IN = "stand-in"
_OWNER_FILE = "owner.txt"
#: Typed reason: a short alias for a deep scratch folder could not be made; the folder is used.
SOCKET_ALIAS_FAILED_REASON = "session_scratch_socket_alias_failed"
#: Typed reason: the short stand-in for a deep uv cache could not be made; the cache stays.
SHORT_UV_CACHE_FAILED_REASON = "session_scratch_short_uv_cache_failed"
#: Typed reason: the short folder for clio-core's IPC sockets could not be made.
SHORT_CORE_IPC_FAILED_REASON = "session_scratch_short_core_ipc_failed"

#: Where a short root may sit, tried in order: ``/tmp`` (POSIX only), the system temp,
#: ``%LOCALAPPDATA%`` (Windows only, for when the system temp is itself deep), and
#: ``<drive>:\.clio-s`` on the target's Windows drive when same-drive temp/local bases are
#: still too deep.
POSIX_TMP = "tmp"
SYSTEM_TEMP = "system-temp"
LOCAL_APP_DATA = "local-app-data"
SAME_DRIVE_ROOT = "same-drive-root"


@dataclass(frozen=True)
class ShortRootRole:
    """What a short root stands in for: the limits it must fit, the room below it, and how."""

    name: str
    #: ``(limit name, headroom)`` pairs; the root must leave each headroom under its limit.
    limits: tuple[tuple[str, int], ...]
    mechanism: str
    failed_reason: str
    #: The bases tried in order; the first whose root fits the budget is used.
    bases: tuple[str, ...] = (SYSTEM_TEMP,)
    #: Used by fenced children: a root in the system temp only while the fence grants it.
    fenced: bool = True
    #: Child folder returned beneath a :data:`STAND_IN` root, counted toward the budget.
    stand_in_child: str = ""


#: ``TMPDIR``/``TEMP``/``TMP``: a ``mkdtemp`` folder and a socket name need about 44 bytes
#: below it (ssh's ``ControlPath`` adds about 35), so ssh's ControlMaster socket, munge,
#: ``multiprocessing`` and Chromium-style singletons fit. A POSIX link may sit in /tmp, the
#: shortest place every user can write and traverse; what is written through it lands in
#: its target.
SOCKET_ROLE = ShortRootRole(
    "socket", ((SOCKET_LIMIT, 44),), LINK, SOCKET_ALIAS_FAILED_REASON, (POSIX_TMP, SYSTEM_TEMP)
)
#: ``UV_CACHE_DIR``: ``uv run --with`` imports packages from the cache itself
#: (``archive-v0/<id>/.../site-packages/...``); CadQuery's deepest native library sits 115
#: characters below it (136 on Linux), so 212 leaves room for deeper wheels. Its entry
#: points start ``#!<cache>/builds-v0/.tmpXXXXXX/bin/python`` (``uvx`` uses
#: ``environments-v2/<name>-<hash>``), so 64 covers the ``#!`` line below the cache.
#: Windows fails on the DLL load ("The filename or extension is too long"), Linux on the
#: shebang (a ``black`` entry point under a 230-character cache), macOS on either.
UV_CACHE_ROLE = ShortRootRole(
    "uv-cache",
    ((PATH_LIMIT, 212), (SHEBANG_LIMIT, 64)),
    STAND_IN,
    SHORT_UV_CACHE_FAILED_REASON,
)
#: ``CLIO_MEMFD_DIR``: clio-core's per-user folder holds its IPC sockets, the longest
#: ``clio_zmq_<port + 3>.ipc`` (18 bytes for any port); 20 adds the separator and the NUL.
#: clio-core refuses a link there (``SystemInfo::CheckMemfdDir`` lstats it), so it gets a
#: real folder with an ``m`` child (keeping ``owner.txt`` in the parent). The daemon and its
#: clients are not fenced. Its default sits under the system temp on Windows, so
#: ``%LOCALAPPDATA%`` and ``<drive>:\.clio-s`` follow when same-drive temp folders are deep.
CORE_IPC_ROLE = ShortRootRole(
    "core-ipc",
    ((SOCKET_LIMIT, 20),),
    STAND_IN,
    SHORT_CORE_IPC_FAILED_REASON,
    (POSIX_TMP, SYSTEM_TEMP, LOCAL_APP_DATA, SAME_DRIVE_ROOT),
    fenced=False,
    stand_in_child="m",
)


def _host_os() -> str:
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "darwin"
    return "linux" if sys.platform.startswith("linux") else "posix"


def _kernel_release() -> tuple[int, int]:
    try:
        major, minor = os.uname().release.split(".")[:2]
        return int(major), int("".join(ch for ch in minor if ch.isdigit()) or 0)
    except (AttributeError, ValueError):
        return (0, 0)


def _os_limits() -> dict[str, int]:
    host = _host_os()
    limits = dict(_OS_LIMITS[host])
    if host == "linux" and _kernel_release() < (5, 1):
        limits[SHEBANG_LIMIT] = _LINUX_OLD_SHEBANG
    return limits


def short_root_budget(role: ShortRootRole) -> int:
    """Longest folder ``role`` keeps in place on this OS (each limit less its headroom)."""

    limits = _os_limits()
    return min(limits[name] - room for name, room in role.limits if name in limits)


def _path_bytes(path: Path | str) -> int:
    """Encoded UTF-8 byte length (matches OS ``sun_path`` and path-byte limits)."""

    return len(str(path).encode("utf-8"))


def _effective_short_path(short: Path, role: ShortRootRole) -> Path:
    return short / role.stand_in_child if role.stand_in_child else short


def _windows_drive(path: Path) -> str:
    """Return normalized Windows drive like ``'D:'`` (stripping verbatim ``\\\\?\\``), or ``''``."""

    from pathlib import PureWindowsPath  # noqa: PLC0415

    drive = path.drive or PureWindowsPath(str(path)).drive
    for prefix in ("\\\\?\\", "\\??\\"):
        if drive.startswith(prefix):
            drive = drive[len(prefix) :]
    return drive if len(drive) == 2 and drive[1] == ":" else ""


def _windows_drive_short_base(target: Path | None) -> Path | None:
    if _host_os() != "windows" or target is None:
        return None
    drive = _windows_drive(target)
    return Path(f"{drive}\\") / ".clio-s" if drive else None


def _same_drive_base(base: Path, target: Path | None) -> Path:
    """Keep ``base`` on ``target``'s Windows drive (``<drive>:\\.clio-s`` when they differ)."""

    if _host_os() != "windows" or target is None:
        return base
    target_drive = _windows_drive(target)
    base_drive = _windows_drive(base)
    if target_drive and target_drive.lower() != base_drive.lower():
        return Path(f"{target_drive}\\") / ".clio-s"
    return base


def _base_dir(kind: str, target: Path | None = None) -> Path | None:
    windows = _host_os() == "windows"
    if kind == POSIX_TMP:
        return Path("/tmp") if not windows and Path("/tmp").is_dir() else None
    if kind == LOCAL_APP_DATA:
        if not windows:
            return None
        local = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        same_drive = _same_drive_base(base, target)
        if same_drive != base:
            return same_drive
        return base if local else None
    if kind == SAME_DRIVE_ROOT:
        return _windows_drive_short_base(target)
    return _same_drive_base(Path(tempfile.gettempdir()), target)


def short_root_digest(target: str, size: int) -> str:
    """Return the path identity used by short-root writers and both startup sweeps."""
    import hashlib  # noqa: PLC0415

    return hashlib.sha256(os.path.normcase(target).encode("utf-8")).hexdigest()[:size]


def _short_path(target: Path, role: ShortRootRole) -> Path:
    digest = short_root_digest(str(target), 16)
    owner = os.getuid() if hasattr(os, "getuid") else "w"
    bases = [base for kind in role.bases if (base := _base_dir(kind, target)) is not None]
    fallback = _same_drive_base(Path(tempfile.gettempdir()), target)
    shorts = [base / f"clio-{owner}-{digest}" for base in bases or [fallback]]
    budget = short_root_budget(role)
    fitting = (
        short for short in shorts if _path_bytes(_effective_short_path(short, role)) <= budget
    )
    return next(
        fitting,
        min(shorts, key=lambda short: _path_bytes(_effective_short_path(short, role))),
    )


def _same_path(left: str, right: Path) -> bool:
    for prefix in ("\\\\?\\", "\\??\\"):  # a junction's target may carry either
        left = left.removeprefix(prefix)
    return os.path.normcase(left.rstrip("\\/")) == os.path.normcase(str(right).rstrip("\\/"))


def _mine(info: os.stat_result) -> bool:
    return not hasattr(os, "getuid") or info.st_uid == os.getuid()


same_path = _same_path
is_mine = _mine


def _windows_drive_short_bases() -> list[Path]:
    """``<drive>:\\.clio-s`` folders for this instance's Windows drives."""

    if _host_os() != "windows":
        return []
    candidates: list[Path] = [
        paths.user_cache_dir(),
        paths.user_config_dir(),
        paths.user_data_dir(),
        paths.user_state_dir(),
        paths.host_state_dir(),
        scratch_root(),
        Path(tempfile.gettempdir()),
    ]
    runtime_override = os.environ.get("CLIO_RUNTIME_STATE_DIR", "").strip()
    if runtime_override:
        candidates.append(Path(runtime_override).expanduser())
    seen: set[str] = set()
    bases: list[Path] = []
    for candidate in candidates:
        drive = _windows_drive(candidate)
        if not drive:
            continue
        key = drive.lower()
        if key not in seen:
            seen.add(key)
            bases.append(Path(f"{drive}\\") / ".clio-s")
    return bases


def short_root_bases() -> list[Path]:
    """Every folder a short root may sit in on this host (for the stale-root sweep)."""

    kinds = (POSIX_TMP, SYSTEM_TEMP, LOCAL_APP_DATA)
    bases = [base for kind in kinds if (base := _base_dir(kind)) is not None]
    seen = {os.path.normcase(str(base)) for base in bases}
    for extra in _windows_drive_short_bases():
        key = os.path.normcase(str(extra))
        if key not in seen:
            seen.add(key)
            bases.append(extra)
    return bases


def _owns_short_root(short: Path, target: Path, role: ShortRootRole) -> bool:
    """Whether ``short`` is this user's ``role`` root for ``target`` (never a foreign name)."""

    try:
        info = short.lstat()
        if not _mine(info):
            return False
        if role.mechanism == LINK:
            is_link = stat.S_ISLNK(info.st_mode) or short.is_junction()
            return is_link and _same_path(os.readlink(short), target)
        if not stat.S_ISDIR(info.st_mode) or short.is_junction():
            return False
        owner = (short / _OWNER_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return _same_path(owner, target)


def _make_folder(folder: Path, *, fenced: bool) -> None:
    """Make ``folder`` and its parents; this user's alone, or inheriting for a fenced child.

    POSIX gets mode 0o700. On Windows Python 3.13+ turns ``mode=0o700`` into a protected,
    owner-only ACL, which cuts off the grants the Windows fence places on the parent (the
    system temp), so a fenced child is refused its own folder. A folder a fenced child uses
    inherits its parent's ACL instead; those parents (the user's temp and state folders) are
    already this user's.
    """

    windows_inherit = fenced and _host_os() == "windows"
    folder.mkdir(mode=0o777 if windows_inherit else _FOLDER_MODE, parents=True, exist_ok=True)


def _dacl_protected(folder: Path) -> bool:
    """Whether ``folder``'s Windows ACL is protected from its parent's (``False`` elsewhere)."""

    if _host_os() != "windows":
        return False
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    api = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    get_security = api.GetFileSecurityW
    get_security.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_security.restype = wintypes.BOOL
    get_control = api.GetSecurityDescriptorControl
    get_control.argtypes = [
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_control.restype = wintypes.BOOL
    dacl_information = 4
    needed = wintypes.DWORD()
    get_security(str(folder), dacl_information, None, 0, ctypes.byref(needed))
    if not needed.value:
        return False
    descriptor = ctypes.create_string_buffer(needed.value)
    if not get_security(
        str(folder), dacl_information, descriptor, needed.value, ctypes.byref(needed)
    ):
        return False
    control, revision = wintypes.WORD(), wintypes.DWORD()
    if not get_control(descriptor, ctypes.byref(control), ctypes.byref(revision)):
        return False
    return bool(control.value & 0x1000)  # SE_DACL_PROTECTED


def _inherit_parent_grants(short: Path, role: ShortRootRole) -> None:
    """Let a fenced stand-in made with a private Windows ACL inherit its parent's again.

    Earlier releases made stand-ins with ``mode=0o700`` (:func:`_make_folder`). Turning
    inheritance on keeps the folder's own entries and lets Windows pass the parent's down
    to what the folder holds.
    """

    if role.mechanism != STAND_IN or not role.fenced or not _dacl_protected(short):
        return
    import subprocess  # noqa: PLC0415

    try:
        subprocess.run(  # noqa: S603
            ["icacls", str(short), "/inheritancelevel:e", "/Q"],  # noqa: S607
            capture_output=True,
            check=True,
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        trace.event("SCRATCH", "%s path=%s error=%r", INHERIT_FAILED_REASON, short, exc)


def _make_short_root(short: Path, target: Path, role: ShortRootRole) -> None:
    if role.mechanism == LINK:
        if _host_os() == "windows":
            import _winapi  # noqa: PLC0415 - CPython's junction call; needs no privilege

            # With the system temp on another drive this is a folder of CLIO's that may be new.
            _make_folder(short.parent, fenced=role.fenced)
            _winapi.CreateJunction(str(target), str(short))  # type: ignore[attr-defined]
        else:
            os.symlink(target, short)
        return
    _make_folder(short, fenced=role.fenced)
    info = short.lstat()
    if not stat.S_ISDIR(info.st_mode) or short.is_junction() or not _mine(info):
        raise FileExistsError(f"{short} is not this user's folder")
    if any(entry.name != _OWNER_FILE for entry in short.iterdir()):
        raise FileExistsError(f"{short} holds another {role.name} root")
    (short / _OWNER_FILE).write_text(f"{target}\n", encoding="utf-8")


def short_root(target: Path, role: ShortRootRole) -> Path:
    """``target``, or a short root of this user's standing in for it when it is too deep.

    One code path for every OS: a ``target`` longer than :func:`short_root_budget` gets
    ``<base>/clio-<uid>-<hash of target>``, one per target, so sessions stay apart; the base
    is the first of the role's bases whose root fits. A :data:`LINK` role gets a symlink
    (POSIX, in ``/tmp``) or a junction (Windows) to ``target``, so its files stay in
    ``target``; a :data:`STAND_IN` role gets a real folder whose ``owner.txt`` names
    ``target``. For a fenced role, anything in the system temp is used only while
    ``paths.allow_system_temp`` grants it to fenced children. A name that exists but is not
    this user's root for ``target`` is never used: ``target`` is. Session roots are removed
    with the session's scratch folder (:func:`remove_session_scratch`).
    A :data:`STAND_IN` judges ``target``'s real path: it exists for loaders that resolve
    links, so a short name through a link is still as deep as where it leads.
    """

    target = _role_target(target, role)
    budget = short_root_budget(role)
    if _path_bytes(target) <= budget:
        return target
    in_system_temp = role.mechanism == STAND_IN or _host_os() == "windows"
    if role.fenced and in_system_temp and not allow_system_temp():
        return target
    short = _short_path(target, role)
    effective = _effective_short_path(short, role)
    if _path_bytes(effective) >= _path_bytes(target):
        return target
    if role.stand_in_child and _path_bytes(effective) > budget:
        return target
    if _owns_short_root(short, target, role):
        _inherit_parent_grants(short, role)
        return short
    try:
        _make_short_root(short, target, role)
    except (OSError, ImportError) as exc:
        trace.event("SCRATCH", "%s path=%s error=%r", role.failed_reason, target, exc)
        return target
    return short if _owns_short_root(short, target, role) else target


def _role_target(target: Path, role: ShortRootRole) -> Path:
    if role.mechanism != STAND_IN:
        return target
    real = os.path.realpath(target)
    return Path(real[4:] if real.startswith("\\\\?\\") else real)


def _remove_short_root(target: Path, role: ShortRootRole) -> None:
    target = _role_target(target, role)
    short = _short_path(target, role)
    if not _owns_short_root(short, target, role):
        return
    try:
        if role.mechanism == STAND_IN:
            from clio_agent.runtime.fenced_removal import remove_tree  # noqa: PLC0415

            remove_tree(short, why=f"short_root_{role.name}")
        elif short.is_junction():
            os.rmdir(short)  # removes the junction, never what it leads to
        else:
            short.unlink()
    except OSError as exc:
        trace.event("SCRATCH", "short_root_remove_failed path=%s error=%r", short, exc)


def socket_safe_dir(folder: Path) -> Path:
    """``folder``, or a short link to it when a unix socket below it would not fit."""

    return short_root(folder, SOCKET_ROLE)


def socket_safe_temp(environment: dict[str, str]) -> dict[str, str]:
    """Each deep ``TMPDIR``/``TEMP``/``TMP`` moved to its :func:`socket_safe_dir` link.

    Returns only the changed keys (empty when nothing changes).
    """

    changed: dict[str, str] = {}
    for key in ("TMPDIR", "TEMP", "TMP"):
        current = environment.get(key, "")
        if _path_bytes(current) <= short_root_budget(SOCKET_ROLE) or not Path(current).is_dir():
            continue
        short = str(socket_safe_dir(Path(current)))
        if short != current:
            changed[key] = short
    return changed


def short_root_path(folder: Path, role: ShortRootRole) -> Path:
    """Path :func:`short_root` would choose for ``folder``, without creating it."""

    budget = short_root_budget(role)
    if _path_bytes(folder) <= budget:
        return folder
    target = _role_target(folder, role)
    short = _short_path(target, role)
    effective = _effective_short_path(short, role)
    if role.stand_in_child and _path_bytes(effective) > budget:
        return folder
    return short if _path_bytes(effective) < _path_bytes(folder) else folder


def short_uv_cache(cache: Path) -> Path:
    """``cache``, or a short stand-in for it when it is too deep for uv's native packages."""

    return short_root(cache, UV_CACHE_ROLE)


def short_core_ipc_dir(folder: Path) -> Path | None:
    """A short folder of this user's for clio-core's IPC sockets, ``None`` when ``folder`` fits.

    ``folder`` is the per-user folder clio-core would pick itself. ``None`` also when it is
    too deep and no short folder could be made; that is logged, and ``folder`` stays.
    ``folder`` is judged as written: a socket's ``sun_path`` is the name clio-core binds, so
    a short name through a link (macOS ``/tmp``) fits and a running daemon keeps it.

    clio-core clears unrecognized files inside ``CLIO_MEMFD_DIR``, so the returned folder is
    an ``m`` child of the stand-in while ``owner.txt`` stays in the stand-in parent for
    ownership reuse and :mod:`clio_agent.runtime.short_root_sweep`.
    """

    budget = short_root_budget(CORE_IPC_ROLE)
    if _path_bytes(folder) <= budget:
        return None
    target = _role_target(folder, CORE_IPC_ROLE)
    short = short_root(folder, CORE_IPC_ROLE)
    if short != target:
        ipc = _effective_short_path(short, CORE_IPC_ROLE)
        if _path_bytes(ipc) <= budget:
            try:
                _make_folder(ipc, fenced=CORE_IPC_ROLE.fenced)
                info = ipc.lstat()
                if stat.S_ISDIR(info.st_mode) and not ipc.is_junction() and _mine(info):
                    return ipc
            except OSError as exc:
                trace.event(
                    "SCRATCH", "%s path=%s error=%r", SHORT_CORE_IPC_FAILED_REASON, ipc, exc
                )
    logger.warning(
        "clio-core IPC folder too deep reason=%s path=%s budget=%d",
        SHORT_CORE_IPC_FAILED_REASON,
        folder,
        budget,
    )
    return None


def remove_session_scratch(session_id: str, *, why: str) -> bool:
    """Remove one session's scratch folder on this machine; return whether one was removed."""

    folder = session_scratch_dir(session_id, create=False)
    if folder is None or not folder.is_dir():
        return False
    _remove_short_root(folder, SOCKET_ROLE)
    _remove_short_root(folder / "uv-cache", UV_CACHE_ROLE)
    # A fenced child's cache is keyed by its first write root, the session's folder.
    child_cache = paths.workspace_cache_dir(folder)
    _remove_short_root(child_cache, SOCKET_ROLE)
    from clio_agent.runtime.fenced_removal import remove_tree  # noqa: PLC0415

    remove_tree(child_cache, why=why)
    if not remove_tree(folder, why=why):
        logger.warning(
            "session scratch remove failed reason=%s why=%s session=%s path=%s",
            REMOVE_FAILED_REASON,
            why,
            session_id,
            folder,
        )
        trace.event(
            "SCRATCH",
            "%s why=%s session=%s path=%s",
            REMOVE_FAILED_REASON,
            why,
            session_id,
            folder,
        )
        return False
    trace.event("SCRATCH", "%s why=%s session=%s path=%s", REMOVED_REASON, why, session_id, folder)
    return True


def sweep(last_activity: Callable[[str], float | None], *, now: float | None = None) -> list[str]:
    """Remove this machine's folders whose session is gone or idle past retention.

    Args:
        last_activity: The session's last activity as epoch seconds, ``None`` when the
            session no longer exists. An exception (the store is not readable) stops the
            sweep without removing that folder.
        now: The current time (epoch seconds), for tests.

    Returns:
        The session ids whose folders were removed.
    """

    root = machine_dir()
    if not root.is_dir():
        return []
    cutoff = (time.time() if now is None else now) - retention_days() * _SECONDS_PER_DAY
    removed: list[str] = []
    for entry in sorted(root.iterdir()):
        sid = _safe_session_id(entry.name)
        if not sid or not entry.is_dir():
            continue
        when = last_activity(sid)
        why = WHY_SESSION_GONE if when is None else WHY_RETENTION if when < cutoff else ""
        if why and remove_session_scratch(sid, why=why):
            removed.append(sid)
    return removed


def short_root_owner_check() -> Callable[[str, str], bool]:
    """Match an ownership record to its name and, for isolated launches, to this home."""
    from clio_agent.arc import home_runtime  # noqa: PLC0415
    from clio_agent.platform_paths import path_is_within  # noqa: PLC0415

    pinned = home_runtime.pinned_state_dir()
    default = home_runtime.desktop_managed() or (
        paths.allow_legacy_host_state()
        and not paths.has_explicit_root("data")
        and not paths.has_explicit_root("cache")
        and not paths.has_explicit_root("config")
    )
    roots: set[Path] = set()
    if pinned is not None or not default:
        roots = {
            paths.user_config_dir(),
            paths.user_data_dir(),
            paths.user_state_dir(),
            paths.user_cache_dir(),
            scratch_root(),
        }
        if pinned is not None:
            roots.add(pinned)
    resolved = {root.resolve() for root in roots}
    roots.update(resolved)

    def matches(owner: str, digest: str) -> bool:
        if not owner or short_root_digest(owner, len(digest)) != digest:
            return False
        if not roots:
            return True
        target = Path(owner)
        # Reject foreign names before probing their targets, then exclude junction escapes.
        if ".." in target.parts or not any(path_is_within(target, root) for root in roots):
            return False
        try:
            real = target.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            trace.event("SCRATCH", "short_root_owner_unresolved path=%s error=%r", target, exc)
            return False
        return any(path_is_within(real, root) for root in resolved)

    return matches


def _orphaned(short: Path, matches: Callable[[str, str], bool]) -> bool:
    """Whether ``short`` is this user's short root and the folder it serves is gone.

    A link serves its target. A stand-in's target may not exist yet (a cache is named before
    it is filled), so it is orphaned only when the folder holding that target is gone too.
    """

    try:
        info = short.lstat()
        if not _mine(info):
            return False
        digest = short.name.rsplit("-", 1)[1]
        if stat.S_ISLNK(info.st_mode) or short.is_junction():
            target = os.readlink(short)
            for prefix in ("\\\\?\\", "\\??\\"):
                target = target.removeprefix(prefix)
            return matches(target.rstrip("\\/"), digest) and not os.path.lexists(target)
        if not stat.S_ISDIR(info.st_mode):
            return False
        owner = (short / _OWNER_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return matches(owner, digest) and not Path(owner).parent.exists()


def sweep_short_roots() -> list[Path]:
    """Remove this user's short roots whose folder is gone; return the removed paths.

    A session's short roots go with its scratch folder (:func:`remove_session_scratch`), but
    a home or state folder deleted by other means leaves them behind in the system temp.
    Only names of this user's form (``clio-<uid>-<16 hex>``) are considered.
    """

    owner = os.getuid() if hasattr(os, "getuid") else "w"
    name = re.compile(rf"clio-{re.escape(str(owner))}-[0-9a-f]{{16}}")
    matches = short_root_owner_check()
    bases = set(short_root_bases())
    removed: list[Path] = []
    for base in sorted(bases):
        try:
            entries = sorted(base.iterdir())
        except OSError:
            continue
        for short in entries:
            if not name.fullmatch(short.name) or not _orphaned(short, matches):
                continue
            try:
                if short.is_junction():
                    os.rmdir(short)  # removes the junction, never what it leads to
                elif short.is_symlink():
                    short.unlink()
                else:
                    from clio_agent.runtime.fenced_removal import remove_tree  # noqa: PLC0415

                    if not remove_tree(short, why="short_root_orphaned"):
                        continue
            except OSError:
                continue
            trace.event("SCRATCH", "%s path=%s", ORPHAN_REMOVED_REASON, short)
            removed.append(short)
    return removed


__all__ = [
    "CREATE_FAILED_REASON",
    "REMOVED_REASON",
    "REMOVE_FAILED_REASON",
    "UNSAFE_ID_REASON",
    "active_scratch_dir",
    "active_session",
    "allow_system_temp",
    "is_mine",
    "machine_dir",
    "machine_name",
    "remove_session_scratch",
    "retention_days",
    "same_path",
    "scratch_root",
    "session_scratch_dir",
    "short_root",
    "short_root_bases",
    "short_root_budget",
    "short_root_digest",
    "short_root_owner_check",
    "short_uv_cache",
    "socket_safe_dir",
    "socket_safe_temp",
    "sweep",
    "sweep_short_roots",
    "system_temp_roots",
]
