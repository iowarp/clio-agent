"""A plugin's process in a Windows AppContainer of its own, where Codex's fence has accounts.

Codex's accounts share the person's logon session, so they separate neither what two programs
read nor their memory. A container does both from its first instruction, and Windows gives it no
network (``docs/design/sdk/plugin-platform/windows-fence.md`` has the sources and measurements).

A container opens only what names one of its *capabilities*. CLIO gives each folder one entry for
a capability of its own, for reading or for writing, once; a launch then gets the capabilities of
the folders it may use. Nothing is denied, so nothing kept from one process is kept from another.
A process can so read what it is given here, and not the rest of the computer.

It is used where :func:`check` says so: Windows keeps containers from the null device, which many
programs open, until something lets CLIO's in. What was found is ``details["containers"]`` of the
sandbox's state. A launch that a list of folders cannot express (:func:`plan`) stays in Codex's
fence, and its record says why.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from clio_agent.runtime import plugin_places
from clio_agent.runtime import windows_container_launch as launch
from clio_agent.runtime.read_rules import FenceReadSpec
from clio_agent.runtime.storage_access import storage_access_roots

logger = logging.getLogger(__name__)

#: Where the sandbox's state keeps what :func:`check` found.
KEY = "containers"
#: The capability every container of CLIO's has, and nothing else: it opens the null device.
COMMON = launch.capability_sid("clio.fence")
#: It is only Windows' own programs and a start: what takes longer is broken.
_CHECK_S = 30
_WRITE, _READ = "(OI)(CI)(M)", "(OI)(CI)(RX)"

#: Runs one ``icacls`` command: its exit code and what it printed.
Run = Callable[[list[str]], tuple[int, str]]


class Containers(StrEnum):
    """Whether plugin processes run in containers here, and why one did not."""

    usable = "containers_usable"
    #: Windows refuses the null device to CLIO's containers.
    null_device_closed = "container_null_device_closed"
    #: A container could not be started.
    not_started = "container_not_started"
    #: A folder it may use has one inside that is closed to it.
    closed_inside = "container_folder_closed_inside"
    #: A folder could not be given to it.
    not_given = "container_folder_not_given"


class NotExpressible(Exception):
    """This launch cannot be put in a container; ``reason`` says why."""

    def __init__(self, reason: Containers, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


@dataclass(frozen=True)
class Plan:
    """What a container is given: each folder or file, for reading or for writing."""

    reads: tuple[Path, ...]
    writes: tuple[Path, ...]

    @property
    def capabilities(self) -> tuple[str, ...]:
        """The container's capabilities, one for each entry."""
        rows = [*((path, False) for path in self.reads), *((path, True) for path in self.writes)]
        return tuple(dict.fromkeys((COMMON, *(capability(path, write=w) for path, w in rows))))


def capability(path: Path, *, write: bool) -> str:
    """The capability that opens ``path``, the same at every launch."""
    place = os.path.normcase(str(path))
    return launch.capability_sid(f"clio.fence.{'write' if write else 'read'}.{place}")


def plan(reads: FenceReadSpec, write_roots: Sequence[Path | str]) -> Plan:
    """The entries of a child that reads ``reads`` (the strict form of its rules) and writes
    ``write_roots``.

    Raises:
        NotExpressible: A folder among them has one inside that is closed to it. An entry on the
            outer folder passes on to all in it, and a container knows no denial.
    """
    writes = _outermost([Path(root).resolve() for root in write_roots])
    given = [Path(root).resolve() for root in reads.roots]
    wanted = _outermost([path for path in given if not _in(path, writes)])
    for place, _ in plugin_places.closed_in(writes):
        raise NotExpressible(Containers.closed_inside, f"{place} is closed to writes")
    read_only, closed = storage_access_roots()
    for place in read_only:
        if _in(place, writes):
            raise NotExpressible(Containers.closed_inside, f"{place} is closed to writes")
    for shut in (*reads.denied, *reads.closes(closed)):
        around = [root for root in (*wanted, *writes) if shut != root and shut.is_relative_to(root)]
        if around and shut.exists():
            raise NotExpressible(Containers.closed_inside, f"{shut} is closed in {around[0]}")
    return Plan(tuple(wanted), tuple(writes))


def _in(path: Path, roots: Sequence[Path]) -> bool:
    return any(path.is_relative_to(root) for root in roots)


def _outermost(paths: Sequence[Path]) -> list[Path]:
    found = [path for path in dict.fromkeys(paths) if path.exists()]
    return [path for path in found if not _in(path, [other for other in found if other != path])]


_LOCK = threading.Lock()
#: What has its entry, as the folder or file it was then.
_GIVEN: dict[tuple[Path, bool], tuple[int, int]] = {}


def give(wanted: Plan, handed: Sequence[Path] = (), run: Run | None = None) -> float:
    """Make the entries of ``wanted`` that are missing; the milliseconds it took.

    ``handed`` are its folders of stored sign-ins. Each file there is closed to all but CLIO's
    user by itself (:func:`.clear_secrets.private_file`), so each gets its entry by itself too.

    Raises:
        NotExpressible: Windows refused one.
    """
    from clio_agent.runtime.sandbox_cli import _run_icacls  # noqa: PLC0415 - import cycle

    started, execute, made = time.perf_counter(), run or _run_icacls, 0
    rows = [*((path, False) for path in wanted.reads), *((path, True) for path in wanted.writes)]
    with _LOCK:
        for path, write in rows:
            sid, stat = capability(path, write=write), path.stat()
            identity = (stat.st_dev, stat.st_ino)
            inside = [
                file
                for folder in handed
                if folder.is_relative_to(path)
                for file in folder.rglob("*")
                if file.is_file()
            ]
            if _GIVEN.get((path, write)) != identity:
                # It is kept on the folder, so a later server finds it there.
                code, listed = execute(["icacls", str(path)])
                if code != 0 or sid not in listed:
                    made += 1
                    _entry(path, sid, write, execute)
                _GIVEN[path, write] = identity
            for file in inside:
                made += 1
                _entry(file, sid, write, execute)
    ms = (time.perf_counter() - started) * 1000
    logger.info("sandbox container given entries=%d ms=%.1f", made, ms)
    return round(ms, 1)


def _entry(path: Path, sid: str, write: bool, run: Run) -> None:
    rights = _WRITE if write else _READ
    if not path.is_dir():
        rights = rights.removeprefix("(OI)(CI)")
    code, said = run(["icacls", str(path), "/grant", f"*{sid}:{rights}", "/Q"])
    if code != 0:
        raise NotExpressible(Containers.not_given, f"{path}: {said.strip()[:200]}")


def command(
    capabilities: Sequence[str], argv: Sequence[str], *, proxy: int = 0, bare: bool = False
) -> tuple[str, list[str]]:
    """The ``(command, args)`` that runs ``argv`` in a container with ``capabilities``.

    ``proxy`` is the port of its channel of CLIO's proxy; without one it stays offline. ``bare``
    starts it without the helper inside.
    """
    config: dict[str, Any] = {"capabilities": list(capabilities), "proxy": proxy}
    if bare:
        config["bare"] = True
    script = str(Path(launch.__file__).resolve())
    return sys.executable, ["-I", "-S", "-B", script, json.dumps(config), "--", *argv]


def check() -> dict[str, Any]:
    """Start a program of Windows' own in a container and have it open the null device."""
    _remove_left()
    program, args = command((COMMON,), ["cmd.exe", "/d", "/c", "type nul > nul"], bare=True)
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv
            [program, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_CHECK_S,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        said = done.stderr.strip()[-300:]
        found = {0: Containers.usable, launch.FAILED: Containers.not_started}.get(
            done.returncode, Containers.null_device_closed
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        said, found = str(exc), Containers.not_started
    if found is not Containers.usable:
        logger.warning("plugins run without containers reason=%s: %s", found, said)
    return {"state": str(found), "detail": said}


def usable(details: Mapping[str, Any]) -> bool:
    """Whether a fence with these ``details`` puts plugin processes in containers."""
    found = details.get(KEY)
    return isinstance(found, dict) and found.get("state") == Containers.usable


def _remove_left() -> None:
    """Remove the containers whose launcher was ended before it could."""
    import psutil  # noqa: PLC0415 - only where the fence has accounts

    folder = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages"
    try:
        for left in folder.glob(f"{launch.PREFIX}*"):
            maker = left.name.removeprefix(launch.PREFIX).partition(".")[0]
            if maker.isdigit() and not psutil.pid_exists(int(maker)):
                launch.remove_profile(left.name)
    except OSError as exc:
        logger.warning("sandbox containers left reason=container_profile_kept: %s", exc)


__all__ = [
    "COMMON",
    "KEY",
    "Containers",
    "NotExpressible",
    "Plan",
    "capability",
    "check",
    "command",
    "give",
    "plan",
    "usable",
]
