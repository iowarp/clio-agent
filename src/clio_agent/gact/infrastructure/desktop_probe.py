"""The desktop session a target has (``TargetFacts.desktop``).

One fact per target: the session ``kind`` and whether a process CLIO starts there
can ``reach`` it. A target that could not be read has no fact (``None``), never
``none``: each probe step that fails leaves a typed reason in the trace
(``desktop_probe_unread step=<step> reason=<reason>``).

* Linux: the account's graphical logind sessions, the X11 and Wayland sockets and
  the process's own ``DISPLAY`` / ``WAYLAND_DISPLAY`` (:mod:`.desktop_linux`);
* Windows: whether the process is in an interactive session and window station
  (``WinSta0``), and whether anyone is signed in at all;
* macOS: whether the process is in a GUI login session (``launchctl managername``
  reads ``Aqua``).

Local targets read these directly; SSH targets run :data:`POSIX_DESKTOP_PROBE` or
:data:`POWERSHELL_DESKTOP_PROBE` inside the one inspection command. Each prints lines
tagged ``clio-desktop|`` that :func:`parse_desktop_lines` reads; they are kept apart
from the capability line, whose parser counts its ``|``:

* ``clio-desktop|linux|<loginctl: ok|failed|missing>``
* ``clio-desktop|session|<id>|Type=.. Class=.. State=.. Remote=.. Display=..``
* ``clio-desktop|x11|<display number>|<owned by the account 0/1>``
* ``clio-desktop|wayland|<socket name>``
* ``clio-desktop|own|<DISPLAY>|<WAYLAND_DISPLAY>``
* ``clio-desktop|windows|<session id>|<interactive 0/1>|<signed-in sessions>``
* ``clio-desktop|macos|<launchctl managername>|<console user>``
* ``clio-desktop|unread|<typed reason>``
"""

from __future__ import annotations

import os
import socket
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from clio_agent.gact.infrastructure.desktop_linux import (
    LinuxChoice,
    LinuxSession,
    LinuxSnapshot,
    decide_linux,
)
from clio_agent.gact.infrastructure.models import DesktopFact
from clio_agent.gact.infrastructure.transport_text import logical_lines
from clio_agent.runtime import trace

#: Prefix of an inspection line carrying a desktop answer.
LINE_PREFIX = "clio-desktop|"

#: Typed reasons a probe step leaves in the trace when the desktop could not be read.
LOGINCTL_FAILED = "loginctl_failed"
LOGINCTL_MISSING = "loginctl_not_found"
SOCKETS_UNREADABLE = "sockets_unreadable"
WINDOWS_SESSION_UNREADABLE = "windows_session_unreadable"
LAUNCHCTL_FAILED = "launchctl_failed"
PLATFORM_NOT_PROBED = "platform_not_probed"
NO_ANSWER = "desktop_probe_no_answer"

#: Run inside the POSIX inspection after ``$os`` is set; one line per answer.
POSIX_DESKTOP_PROBE = (
    'if [ "$os" = Darwin ]; then '
    "printf 'clio-desktop|macos|%s|%s\\n' \"$(launchctl managername 2>/dev/null)\" "
    '"$(stat -f %Su /dev/console 2>/dev/null)"; '
    "else dk_uid=$(id -u); "
    "if command -v loginctl >/dev/null 2>&1; then "
    "if dk_list=$(loginctl list-sessions --no-legend 2>/dev/null); then "
    "printf 'clio-desktop|linux|ok\\n'; "
    "printf '%s\\n' \"$dk_list\" | awk -v u=\"$dk_uid\" '$2==u{print $1}' | "
    "while read -r dk_s; do "
    'printf \'clio-desktop|session|%s|%s\\n\' "$dk_s" "$(loginctl show-session "$dk_s" '
    "-p Type -p Class -p State -p Remote -p Display 2>/dev/null | tr '\\n' ' ')\"; done; "
    "else printf 'clio-desktop|linux|failed\\n'; fi; "
    "else printf 'clio-desktop|linux|missing\\n'; fi; "
    'for dk_f in /tmp/.X11-unix/X*; do if [ -S "$dk_f" ]; then dk_o=0; '
    '[ -O "$dk_f" ] && dk_o=1; printf \'clio-desktop|x11|%s|%s\\n\' "${dk_f##*/X}" "$dk_o"; fi; done; '
    'dk_rd="${XDG_RUNTIME_DIR:-/run/user/$dk_uid}"; '
    'for dk_f in "$dk_rd"/wayland-*; do if [ -S "$dk_f" ]; then '
    "printf 'clio-desktop|wayland|%s\\n' \"${dk_f##*/}\"; fi; done; "
    'printf \'clio-desktop|own|%s|%s\\n\' "${DISPLAY:-}" "${WAYLAND_DISPLAY:-}"; fi'
)
#: The Windows inspection's desktop line (PowerShell): the process's session, whether
#: its window station is the interactive one, and the explorer sessions that are signed in.
POWERSHELL_DESKTOP_PROBE = (
    "try{$ds=[Diagnostics.Process]::GetCurrentProcess().SessionId;"
    "$du=[int][Environment]::UserInteractive;"
    "$dn=@(Get-Process -Name explorer -ErrorAction SilentlyContinue | "
    "Where-Object {$_.SessionId -gt 0}).Count;"
    "Write-Output ('clio-desktop|windows|'+$ds+'|'+$du+'|'+$dn)}"
    "catch{Write-Output 'clio-desktop|unread|windows_session_unreadable'};"
)


def _unread(step: str, reason: str, detail: str = "") -> None:
    """Record, typed, that one probe step could not read the desktop."""

    trace.event("INFRASTRUCTURE", "desktop_probe_unread step=%s reason=%s %s", step, reason, detail)


# ------------------------------------------------------------------ decisions


def decide_windows(session_id: int, interactive: bool, signed_in_sessions: int) -> DesktopFact:
    """A Windows process in an interactive window station of a user session reaches it.

    Anything else (a service, an SSH login: session 0, a ``Service-0x0-..`` window
    station) cannot; the target still has a desktop when someone is signed in.
    """

    if interactive and session_id > 0:
        return DesktopFact(kind="windows", reachable=True)
    return DesktopFact(kind="windows" if signed_in_sessions > 0 else "none", reachable=False)


def decide_macos(manager: str, console_user: str) -> DesktopFact:
    """A macOS process in the ``Aqua`` login session reaches the desktop; one outside it
    (an SSH login, a daemon) does not, even while someone is signed in at the console."""

    if manager.strip() == "Aqua":
        return DesktopFact(kind="macos", reachable=True)
    signed_in = console_user.strip() not in {"", "root", "loginwindow", "_mbsetupuser"}
    return DesktopFact(kind="macos" if signed_in else "none", reachable=False)


# -------------------------------------------------------------------- parsing


def _properties(text: str) -> dict[str, str]:
    return {
        key: value
        for key, _, value in (token.partition("=") for token in text.split())
        if key and _
    }


def _session_from(session_id: str, text: str) -> LinuxSession:
    props = _properties(text)
    return LinuxSession(
        id=session_id,
        type=props.get("Type", ""),
        klass=props.get("Class", ""),
        state=props.get("State", ""),
        remote=props.get("Remote", "no") == "yes",
        display=props.get("Display", ""),
    )


def _int(text: str) -> int | None:
    text = text.strip()
    return int(text) if text.isascii() and text.isdigit() else None


def parse_desktop_lines(text: str) -> DesktopFact | None:
    """The desktop fact in an inspection's ``clio-desktop|...`` lines.

    ``None`` when the target answered no desktop line or answered that it could not
    read one: the reason is traced, never reported as ``none``.
    """

    known = (LINE_PREFIX, "clio-gpu-", "clio-agent-data|", "rt|", "id|")
    rows = [
        line[len(LINE_PREFIX) :].split("|")
        for line in logical_lines(text, known)
        if line.startswith(LINE_PREFIX)
    ]
    if not rows:
        _unread("remote", NO_ANSWER)
        return None
    sessions: list[LinuxSession] = []
    x11: list[tuple[str, bool]] = []
    wayland: list[str] = []
    own = ["", ""]
    sessions_unread = False
    for fields in rows:
        tag, rest = fields[0], fields[1:]
        if tag == "unread":
            _unread("remote", rest[0] if rest else NO_ANSWER)
            return None
        if tag == "windows" and len(rest) >= 3:
            session_id, interactive, signed_in = _int(rest[0]), rest[1] == "1", _int(rest[2])
            if session_id is None or signed_in is None:
                _unread("remote", WINDOWS_SESSION_UNREADABLE, "line=malformed")
                return None
            return decide_windows(session_id, interactive, signed_in)
        if tag == "macos" and rest:
            if not rest[0].strip():
                _unread("remote", LAUNCHCTL_FAILED)
                return None
            return decide_macos(rest[0], rest[1] if len(rest) > 1 else "")
        if tag == "linux" and rest:
            if rest[0] == "failed":
                sessions_unread = True
                _unread("remote", LOGINCTL_FAILED)
            elif rest[0] == "missing":
                trace.event("INFRASTRUCTURE", "desktop_probe_note reason=%s", LOGINCTL_MISSING)
        elif tag == "session" and len(rest) >= 2:
            sessions.append(_session_from(rest[0], "|".join(rest[1:])))
        elif tag == "x11" and len(rest) >= 2 and rest[0].isdigit():
            x11.append((rest[0], rest[1] == "1"))
        elif tag == "wayland" and rest and rest[0]:
            wayland.append(rest[0])
        elif tag == "own":
            own = [*rest, "", ""][:2]
    choice = decide_linux(
        LinuxSnapshot(
            sessions=tuple(sessions),
            x11_sockets=tuple(x11),
            wayland_sockets=tuple(wayland),
            own_display=own[0],
            own_wayland=own[1],
            sessions_unread=sessions_unread,
        )
    )
    if choice.unread:
        return None
    return choice.fact


# ---------------------------------------------------------------- local reads

_PROBE_TIMEOUT_S = 10


def _socket_live(path: str) -> bool:
    """Whether something accepts connections on the unix socket ``path``."""

    if sys.platform == "win32":
        return False
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(1.0)
    try:
        probe.connect(path)
    except OSError:
        return False
    finally:
        probe.close()
    return True


def _x11_sockets(uid: int) -> tuple[tuple[str, bool], ...]:
    if sys.platform == "win32":
        return ()
    folder = Path("/tmp/.X11-unix")
    found: list[tuple[str, bool]] = []
    try:
        names = sorted(name for name in os.listdir(folder) if name[1:].isdigit())
    except FileNotFoundError:
        return ()
    except OSError as exc:
        _unread("x11_sockets", SOCKETS_UNREADABLE, str(exc))
        return ()
    for name in names:
        path = str(folder / name)
        try:
            info = os.stat(path)
        except OSError:
            continue
        if name.startswith("X") and stat.S_ISSOCK(info.st_mode) and _socket_live(path):
            found.append((name[1:], info.st_uid == uid))
    return tuple(found)


def _runtime_dir(uid: int) -> str:
    own = os.environ.get("XDG_RUNTIME_DIR", "")
    return own if own.startswith("/") else f"/run/user/{uid}"


def _wayland_sockets(uid: int) -> tuple[str, ...]:
    folder = Path(_runtime_dir(uid))
    try:
        names = sorted(name for name in os.listdir(folder) if name.startswith("wayland-"))
    except FileNotFoundError:
        return ()
    except OSError as exc:
        _unread("wayland_sockets", SOCKETS_UNREADABLE, str(exc))
        return ()
    live: list[str] = []
    for name in names:
        path = str(folder / name)
        try:
            is_socket = stat.S_ISSOCK(os.stat(path).st_mode)
        except OSError:
            continue
        if is_socket and _socket_live(path):
            live.append(name)
    return tuple(live)


def _loginctl_sessions(uid: int) -> tuple[tuple[LinuxSession, ...], bool]:
    """``(sessions, unread)``: the account's logind sessions, and whether listing failed."""

    try:
        listed = subprocess.run(
            ["loginctl", "list-sessions", "--no-legend"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
            check=False,
        )
    except FileNotFoundError:
        trace.event("INFRASTRUCTURE", "desktop_probe_note reason=%s", LOGINCTL_MISSING)
        return (), False
    except (OSError, subprocess.SubprocessError) as exc:
        _unread("loginctl", LOGINCTL_FAILED, type(exc).__name__)
        return (), True
    if listed.returncode != 0:
        _unread("loginctl", LOGINCTL_FAILED, f"exit={listed.returncode}")
        return (), True
    sessions: list[LinuxSession] = []
    for row in listed.stdout.splitlines():
        parts = row.split()
        if len(parts) < 2 or parts[1] != str(uid):
            continue
        try:
            shown = subprocess.run(
                [
                    "loginctl",
                    "show-session",
                    parts[0],
                    "-p",
                    "Type",
                    "-p",
                    "Class",
                    "-p",
                    "State",
                    "-p",
                    "Remote",
                    "-p",
                    "Display",
                    "-p",
                    "Leader",
                ],
                capture_output=True,
                text=True,
                timeout=_PROBE_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            _unread("loginctl_show", LOGINCTL_FAILED, type(exc).__name__)
            return (), True
        if shown.returncode != 0:
            _unread("loginctl_show", LOGINCTL_FAILED, f"exit={shown.returncode}")
            return (), True
        session = _session_from(parts[0], shown.stdout.replace("\n", " "))
        leader = _int(_properties(shown.stdout.replace("\n", " ")).get("Leader", ""))
        sessions.append(replace(session, leader=leader))
    return tuple(sessions), False


def _read_linux() -> LinuxChoice:
    if sys.platform == "win32":  # never reached: read_local chooses by platform
        return LinuxChoice("none", False, unread=True)
    uid = os.getuid()
    sessions, unread = _loginctl_sessions(uid)
    return decide_linux(
        LinuxSnapshot(
            sessions=sessions,
            x11_sockets=_x11_sockets(uid),
            wayland_sockets=_wayland_sockets(uid),
            own_display=os.environ.get("DISPLAY", ""),
            own_wayland=os.environ.get("WAYLAND_DISPLAY", ""),
            sessions_unread=unread,
        )
    )


def _read_windows() -> DesktopFact | None:
    if sys.platform != "win32":  # never reached: read_local chooses by platform
        return None
    import ctypes  # noqa: PLC0415 - Windows only
    from ctypes import wintypes  # noqa: PLC0415

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32.GetCurrentProcessId.restype = wintypes.DWORD
    user32.GetProcessWindowStation.restype = wintypes.HANDLE
    user32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]

    def session_of(pid: int) -> int | None:
        found = wintypes.DWORD()
        if not kernel32.ProcessIdToSessionId(pid, ctypes.byref(found)):
            return None
        return int(found.value)

    own = session_of(int(kernel32.GetCurrentProcessId()))
    station = user32.GetProcessWindowStation()
    name = ctypes.create_unicode_buffer(256)
    needed = wintypes.DWORD()
    uoi_name = 2
    if (
        own is None
        or not station
        or not user32.GetUserObjectInformationW(
            station, uoi_name, name, ctypes.sizeof(name), ctypes.byref(needed)
        )
    ):
        _unread("windows_session", WINDOWS_SESSION_UNREADABLE, f"error={ctypes.get_last_error()}")
        return None
    interactive = name.value == "WinSta0"
    if interactive and own > 0:
        return decide_windows(own, True, 1)
    import psutil  # noqa: PLC0415

    signed_in = 0
    try:
        for process in psutil.process_iter(["name", "pid"]):
            if str(process.info.get("name") or "").lower() == "explorer.exe":
                session = session_of(int(process.info["pid"]))
                signed_in += 1 if session is not None and session > 0 else 0
    except (psutil.Error, OSError) as exc:
        _unread("windows_signed_in", WINDOWS_SESSION_UNREADABLE, type(exc).__name__)
        return None
    return decide_windows(own, interactive, signed_in)


def _read_macos() -> DesktopFact | None:
    try:
        manager = subprocess.run(
            ["launchctl", "managername"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _unread("launchctl", LAUNCHCTL_FAILED, type(exc).__name__)
        return None
    if manager.returncode != 0 or not manager.stdout.strip():
        _unread("launchctl", LAUNCHCTL_FAILED, f"exit={manager.returncode}")
        return None
    console_user = ""
    if sys.platform != "win32":
        import pwd  # noqa: PLC0415 - POSIX only

        try:
            console_user = pwd.getpwuid(os.stat("/dev/console").st_uid).pw_name
        except (OSError, KeyError):
            console_user = ""
    return decide_macos(manager.stdout, console_user)


@dataclass(frozen=True)
class LocalDesktop:
    """The desktop of the computer this CLIO runs on, as read once.

    ``fact`` is what the API shows. ``choice`` (Linux) is where the session lives:
    :meth:`variables` reads from it what a process outside the session needs, which
    never goes on the wire.
    """

    fact: DesktopFact | None
    choice: LinuxChoice | None = None

    def variables(self) -> dict[str, str]:
        """The session's ``DISPLAY``, ``XAUTHORITY``, ``XDG_RUNTIME_DIR``,
        ``DBUS_SESSION_BUS_ADDRESS`` and ``WAYLAND_DISPLAY`` that exist; empty on
        Windows and macOS, and when there is no reachable session."""

        if sys.platform == "win32" or self.choice is None:
            return {}
        if not self.fact or not self.fact.reachable:
            return {}
        from clio_agent.gact.infrastructure.desktop_session_env import (  # noqa: PLC0415
            linux_session_variables,
        )

        return linux_session_variables(self.choice, os.getuid())


def read_local() -> LocalDesktop:
    """Read this computer's desktop now (one fresh read, no memo)."""

    if sys.platform == "win32":
        return LocalDesktop(_read_windows())
    if sys.platform == "darwin":
        return LocalDesktop(_read_macos())
    if sys.platform.startswith("linux"):
        choice = _read_linux()
        return LocalDesktop(None if choice.unread else choice.fact, choice)
    _unread("platform", PLATFORM_NOT_PROBED, sys.platform)
    return LocalDesktop(None)


#: A read is reused for this long. Availability is asked on every connector row, and a
#: person signing in or out is seen within seconds, never stale across requests.
MEMO_SECONDS = 3.0
_MEMO_LOCK = threading.Lock()
_MEMO: list[tuple[float, LocalDesktop]] = []


def local_desktop(max_age: float = MEMO_SECONDS) -> LocalDesktop:
    """This computer's desktop, reusing a read less than ``max_age`` seconds old."""

    now = time.monotonic()
    with _MEMO_LOCK:
        if _MEMO and now - _MEMO[0][0] < max_age:
            return _MEMO[0][1]
    fresh = read_local()
    with _MEMO_LOCK:
        _MEMO[:] = [(time.monotonic(), fresh)]
    return fresh


def forget_local() -> None:
    """Drop the memoized read (the next :func:`local_desktop` reads again)."""

    with _MEMO_LOCK:
        _MEMO.clear()


__all__ = [
    "LINE_PREFIX",
    "POSIX_DESKTOP_PROBE",
    "POWERSHELL_DESKTOP_PROBE",
    "LocalDesktop",
    "decide_macos",
    "decide_windows",
    "forget_local",
    "local_desktop",
    "parse_desktop_lines",
    "read_local",
]
