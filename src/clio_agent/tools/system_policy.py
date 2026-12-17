"""Whether the operating system refused to run a server's executable (HS5).

An executable can be refused before it runs by a policy of this computer that CLIO cannot
override. Only errors with a documented source are recognised; a plain "permission
denied" (a file with no execute bit, a folder the account cannot read) is not one.

Windows, ``OSError.winerror`` of the failed process creation:

* ``4551`` ``ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION``: App Control for Business
  (Device Guard) or Smart App Control blocked the file. The constant is in the Windows
  SDK's ``winerror.h`` (10.0.14393.0 and later); Microsoft Learn's system error code
  pages do not list it.
* ``1260`` ``ERROR_ACCESS_DISABLED_BY_POLICY``: "This program is blocked by group
  policy" (AppLocker, Software Restriction Policies). Microsoft Learn, System Error
  Codes (1000-1299).
* ``225`` ``ERROR_VIRUS_INFECTED``: the security software on the computer refused the file
  ("the file contains a virus or potentially unwanted software"). Microsoft Learn, System
  Error Codes (0-499). That is the computer's own security policy refusing the file, so
  it is mapped.

Not mapped, with the reason: ``226`` ``ERROR_VIRUS_DELETED`` (the file was removed, so the
start fails as a missing file); ``4550`` and ``4552`` (the neighbours of 4551: one is a
rollback-detected condition and one an invalid policy, neither a refusal of this file, and
Microsoft's pages do not document them); ``193`` ``ERROR_BAD_EXE_FORMAT`` and ``5``
``ERROR_ACCESS_DENIED`` (an ordinary bad file or permission).

macOS: a quarantined executable that the system will not run is reported as ``EPERM``
("Operation not permitted", distinct from ``EACCES``, the ordinary permission error) by
``posix_spawn`` per Apple's developer forums, and only ``EPERM`` on a file that carries
the ``com.apple.quarantine`` extended attribute is mapped. Unproven until someone sees it
on a Mac: that this exact pairing is what Gatekeeper produces for a process started by
``subprocess``, and whether a refused binary is instead killed with SIGKILL after it has
started (a code-signature failure), which is not distinguishable from any other kill and
is not mapped.

Linux has no equivalent refusal that is not an ordinary permission error.
"""

from __future__ import annotations

import errno
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from clio_agent.runtime import trace

#: The typed reason on the wire (connector row error code, mount failure, preparation).
REASON = "blocked_by_system_policy"

#: ``winerror`` -> the documented constant name.
WINDOWS_REFUSALS: dict[int, str] = {
    4551: "ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION",
    1260: "ERROR_ACCESS_DISABLED_BY_POLICY",
    225: "ERROR_VIRUS_INFECTED",
}
QUARANTINE_ATTRIBUTE = "com.apple.quarantine"
_ATTRIBUTE = "clio_system_policy_refusal"


@dataclass(frozen=True)
class Refusal:
    """A system refusal to run ``path``: which documented error said so."""

    path: str
    source: (
        str  # "winerror 4551 ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION", "errno EPERM + quarantine"
    )

    @property
    def message(self) -> str:
        """The sentence a person and the agent read."""

        return (
            f"This computer's security policy refused to run {self.path}. CLIO cannot "
            "override that: someone who manages this computer has to allow the file, or "
            "another program has to be used."
        )


def quarantined(path: str) -> bool:
    """Whether ``path`` carries the macOS quarantine attribute (``xattr -p``)."""

    try:
        done = subprocess.run(  # noqa: S603 - fixed argv
            ["/usr/bin/xattr", "-p", QUARANTINE_ATTRIBUTE, path],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        trace.event("TOOLS", "system_policy_quarantine_unread path=%s (%s)", path, exc)
        return False
    return done.returncode == 0


def refusal(
    exc: BaseException,
    command: str = "",
    *,
    platform: str | None = None,
    has_quarantine: Callable[[str], bool] = quarantined,
) -> Refusal | None:
    """The refusal ``exc`` reports, or ``None`` when it is not a system policy refusal."""

    if not isinstance(exc, OSError):
        return None
    where = platform or sys.platform
    filename = exc.filename if isinstance(exc.filename, str) else ""
    path = filename or command
    winerror = getattr(exc, "winerror", None)
    if where == "win32" and isinstance(winerror, int) and winerror in WINDOWS_REFUSALS:
        return Refusal(path or "the program", f"winerror {winerror} {WINDOWS_REFUSALS[winerror]}")
    if where == "darwin" and exc.errno == errno.EPERM and path and has_quarantine(path):
        return Refusal(path, f"errno EPERM on a file with {QUARANTINE_ATTRIBUTE}")
    return None


def _walk(exc: BaseException) -> Iterator[BaseException]:
    pending: list[BaseException] = [exc]
    seen: set[int] = set()
    while pending and len(seen) < 64:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        elif current.__context__ is not None:
            pending.append(current.__context__)


def attach(exc: BaseException, command: str, *, platform: str | None = None) -> None:
    """Record, on each refusing error in ``exc``'s chain, which file was refused.

    Called where the spawn's error is first caught (the transport knows the executable;
    Windows' process-creation errors do not name it). Nothing changes for any other error.
    ``platform`` names the system whose errors these are, the running one by default.
    """

    for leaf in _walk(exc):
        found = refusal(leaf, command, platform=platform)
        if found is not None:
            setattr(leaf, _ATTRIBUTE, found)
            trace.event("TOOLS", "%s path=%s source=%s", REASON, found.path, found.source)


def find(exc: BaseException) -> Refusal | None:
    """The system refusal in ``exc``'s chain (attached at the spawn, else recognised)."""

    for leaf in _walk(exc):
        attached = getattr(leaf, _ATTRIBUTE, None)
        if isinstance(attached, Refusal):
            return attached
        found = refusal(leaf)
        if found is not None:
            return found
    return None


__all__ = ["REASON", "WINDOWS_REFUSALS", "Refusal", "attach", "find", "quarantined", "refusal"]
