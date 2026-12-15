"""The variables a process outside a Linux desktop session needs to reach it.

A CLIO started over SSH has none of the session's variables. The session is found
by :mod:`~clio_agent.gact.infrastructure.desktop_probe`; this reads, from the
session's own processes and the account's runtime directory, the five a client of the
display needs. Only variables that exist are returned.
"""

from __future__ import annotations

import glob
import os
from pathlib import Path

from clio_agent.gact.infrastructure.desktop_linux import LinuxChoice

SESSION_VARIABLES = (
    "DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "WAYLAND_DISPLAY",
)
#: Processes of the account looked at while the session's own variables are still missing.
MAX_PROCESSES_SCANNED = 400


def _environ_of(pid: int) -> dict[str, str]:
    """A process's environment; empty when it is gone or not readable by this account."""

    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return {}
    pairs = (item.partition(b"=") for item in raw.split(b"\0") if item)
    return {
        key.decode("utf-8", "replace"): value.decode("utf-8", "replace") for key, _, value in pairs
    }


def _from_session_processes(choice: LinuxChoice, uid: int, found: dict[str, str]) -> None:
    """Fill ``found`` from the session leader, then from other processes of the session."""

    session = choice.session
    if session is None:
        return
    if session.leader:
        for key, value in _environ_of(session.leader).items():
            if key in SESSION_VARIABLES and value:
                found.setdefault(key, value)
    scanned = 0
    try:
        pids = sorted(int(name) for name in os.listdir("/proc") if name.isdigit())
    except OSError:
        return
    for pid in pids:
        if all(key in found for key in ("XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")):
            return
        try:
            if os.stat(f"/proc/{pid}").st_uid != uid:
                continue
        except OSError:
            continue
        scanned += 1
        if scanned > MAX_PROCESSES_SCANNED:
            return
        environ = _environ_of(pid)
        if environ.get("XDG_SESSION_ID") != session.id:
            continue
        for key in SESSION_VARIABLES:
            if environ.get(key):
                found.setdefault(key, environ[key])


def _newest(pattern: str) -> str:
    matches = [path for path in glob.glob(pattern) if os.path.isfile(path)]
    return max(matches, key=os.path.getmtime) if matches else ""


def linux_session_variables(choice: LinuxChoice, uid: int) -> dict[str, str]:
    """The session variables of ``choice`` that exist, for a process outside the session."""

    found: dict[str, str] = {}
    _from_session_processes(choice, uid, found)
    runtime = found.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
    if os.path.isdir(runtime):
        found["XDG_RUNTIME_DIR"] = runtime
        bus = os.path.join(runtime, "bus")
        if "DBUS_SESSION_BUS_ADDRESS" not in found and os.path.exists(bus):
            found["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
    if choice.display:
        found["DISPLAY"] = choice.display
    if choice.wayland:
        found["WAYLAND_DISPLAY"] = choice.wayland
    if choice.display and "XAUTHORITY" not in found:
        home = os.path.expanduser("~")
        candidates = (
            os.path.join(home, ".Xauthority"),
            os.path.join(runtime, "gdm", "Xauthority"),
            _newest(os.path.join(runtime, ".mutter-Xwaylandauth.*")),
        )
        authority = next((path for path in candidates if path and os.path.isfile(path)), "")
        if authority:
            found["XAUTHORITY"] = authority
    return {key: found[key] for key in SESSION_VARIABLES if found.get(key)}
