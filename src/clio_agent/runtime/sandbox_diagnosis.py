"""Why a confined call failed at the sandbox boundary, in the call's own result (#1905).

Every agent-driven spawn is fenced (:mod:`clio_agent.runtime.sandbox`). When the fence
blocks a write, the child only sees an OS denial: a non-zero exit and stderr. This module
turns that denial into one typed diagnosis the confined seam attaches to its result, so
the model reads which folder was blocked and how to ask for it, and the provenance code
(:mod:`clio_agent.gact.artifacts.violations`) records the same object instead of parsing
the denial a second time.

:func:`diagnose_boundary` works in three steps, all of which must agree for a confirmed
diagnosis:

1. a denial signature in stderr (:data:`DENIAL_SIGNATURES`, one table for every platform;
   Windows text is localized, so its numeric codes match on their own);
2. candidate paths from the denial lines, relative ones resolved against ``cwd``.
   Command text alone cannot identify what was denied;
3. the territory check: only candidates outside every write root the seam gave the fence
   stay. A denied path inside the territory (a read-only file in the workspace), or one
   the person's own account could not write either (an ordinary file permission, so a
   folder grant would not help), is an ordinary permission error and gets no diagnosis.
   Neither does one a Block read rule names (stored secrets), which no grant opens.

A denial with no path at all gives a hedged ``possible`` diagnosis. An exit code of 740
or "requires elevation" gives ``elevation_required``, which no folder grant can fix. On
Windows, ``ERROR_CANT_ACCESS_FILE`` (1920) as a program starts gives ``launch_blocked``: a
packaged app the fence cannot start at all. A fence that did not start itself (its own
configuration, set-up or helper failed) gives ``fence_start_failed`` before anything else is
read from the text, since the program never ran; and what CLIO's helpers in the fence report
about themselves (:func:`_of_programs`) is no denial either. On
the honest floor (mechanism ``none``) nothing is diagnosed: no fence can have caused it.

The diagnosis only adds a field; it never changes the exit code, stdout or stderr, never
reruns anything and never raises a permission prompt by itself.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any, Literal

from clio_agent.runtime import plugin_places
from clio_agent.runtime import sandbox_read_denial as rd
from clio_agent.runtime.console_wrap import unwrapped

KIND_WRITE_DENIED = "write_denied"
KIND_ELEVATION_REQUIRED = "elevation_required"
#: Blocked inside the write roots, on a path the server's own account may write: the
#: sandboxed child lacks the account's privileges there (a root server's child cannot
#: replace another account's files), so no folder grant helps; the command may run
#: outside the sandbox with the person's allow (:mod:`.sandbox_outside`).
KIND_PRIVILEGE_DENIED = "privilege_denied"
#: The fence refused to start the program itself, before it ran: on Windows a packaged
#: (MSIX or Store) app, such as winget, starts only outside the sandbox, so no folder
#: grant helps; the command may run outside the sandbox with the person's allow.
KIND_LAUNCH_BLOCKED = "launch_blocked"
#: The fence itself did not start, so the program never ran and nothing was kept from it.
#: ``signature`` is one of the ``FENCE_*`` reasons.
KIND_FENCE_START_FAILED = "fence_start_failed"
#: A write where plugins and the records of trust live, which no folder grant opens
#: (:mod:`.plugin_places`).
KIND_PLUGIN_PLACE = "plugin_place_protected"
CONFIRMED = "confirmed"
POSSIBLE = "possible"

#: Which confined seam produced the denial: the retry the message names depends on it.
Seam = Literal["shell", "script", "tool"]

#: ``ERROR_ELEVATION_REQUIRED``: Windows refuses to start a program that needs admin.
ELEVATION_EXIT_CODE = 740

#: The denial table: ``(name, pattern)``. A ``path`` group, when present, is the denied
#: path itself. Windows messages are localized, so the numeric codes and exception names
#: match on their own; the English text forms are what POSIX shells and tools print.
DENIAL_SIGNATURES: tuple[tuple[str, re.Pattern[str]], ...] = (
    # PowerShell: "Access to the path 'C:\...' is denied."
    ("ERROR_ACCESS_DENIED", re.compile(r"Access to the path '(?P<path>[^']+)' is denied")),
    ("ERROR_ACCESS_DENIED", re.compile(r"\bUnauthorizedAccessException\b")),
    ("ERROR_ACCESS_DENIED", re.compile(r"\[WinError 5\]")),
    ("ERROR_ACCESS_DENIED", re.compile(r"0x80070005", re.IGNORECASE)),
    ("ERROR_ACCESS_DENIED", re.compile(r"\bAccess is denied\b", re.IGNORECASE)),
    ("EACCES", re.compile(r"\[Errno 13\]")),
    ("EROFS", re.compile(r"\[Errno 30\]")),
    ("EPERM", re.compile(r"\[Errno 1\]")),
    ("EROFS", re.compile(r"\bRead-only file system\b", re.IGNORECASE)),
    ("EPERM", re.compile(r"\bOperation not permitted\b", re.IGNORECASE)),
    ("EACCES", re.compile(r"\bPermission denied\b", re.IGNORECASE)),
    ("EACCES", re.compile(r"\bEACCES\b")),
    ("EROFS", re.compile(r"\bEROFS\b")),
    ("EPERM", re.compile(r"\bEPERM\b")),
)

#: "It is not there": what a fence that hides a closed folder makes a program say.
_MISSING = re.compile(
    r"\bNo such file or directory\b|\[Errno 2\]|\bENOENT\b|\[WinError [23]\]", re.IGNORECASE
)
_BEFORE_MISSING = re.compile(r"(\S+): No such file or directory", re.IGNORECASE)

#: The ``signature`` of a diagnosis made from a sign-in that failed for want of a closed file.
SIGN_IN_MISSED = "SIGN_IN_MISSED"
#: The ``signature`` of one made from a program that could not be started since it is closed.
PROGRAM_UNREADABLE = "PROGRAM_UNREADABLE"

#: The reasons of :data:`KIND_FENCE_START_FAILED`: its configuration could not be read, the
#: system refused to set it up, or a program of CLIO's that starts inside it is missing.
FENCE_CONFIGURATION = "fence_configuration_unreadable"
FENCE_SETUP = "fence_setup_failed"
FENCE_HELPER = "fence_helper_unreadable"
#: How each says so, as the first line of an output that has nothing of the program's.
_FENCE_FAILURES: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Codex, about the layer CLIO wrote for this spawn, or about the person's own config.toml,
    # which it reads too: with its place in the file, so it could be read and has a mistake.
    (
        FENCE_CONFIGURATION,
        re.compile(
            r"Error: .*(?:\bclio-sb-[0-9a-f]+(?:-\d+)?\.config\.toml|\bconfig\.toml:\d+:\d+:"
            r"|default_permissions requires|CODEX_HOME points to)"
        ),
    ),
    (FENCE_SETUP, re.compile(r"landlock_exec reason=\w+")),
    (FENCE_SETUP, re.compile(r"bwrap: ")),
    (FENCE_SETUP, re.compile(r"error building bubblewrap command: ")),
    (
        FENCE_HELPER,
        re.compile(
            r".*can't open file '" + re.escape(str(Path(__file__).resolve().parent)) + r"[\\/]"
        ),
    ),
)
#: Programs whose own use of bubblewrap fails in the same words.
_USES_BWRAP = re.compile(r"\b(?:bwrap|flatpak|toolbox|podman|buildah)\b")
#: Lines that are about CLIO's own helpers, proxy and folders, not about the program's files.
#: ``clio: could not run ...`` and ``clio: ssh ...`` are about those.
_OWN_NOTICE = re.compile(
    r"clio: (?!could not run |ssh )|CLIO loopback publishing unavailable:"
    r"|WARNING: proceeding, even though we could not create PATH aliases"
)

_ELEVATION_TEXT = re.compile(
    r"requires elevation|\bERROR_ELEVATION_REQUIRED\b"
    # sudo asking for a password a confined, terminal-less command cannot give (macOS, Linux)
    r"|sudo: (?:a terminal is required|a password is required|no tty present)",
    re.IGNORECASE,
)
#: ``ERROR_CANT_ACCESS_FILE`` (1920) when Windows starts a program under the fence: a
#: packaged app's execution alias cannot be opened from the sandbox's token. The numeric
#: forms match in any UI language.
_LAUNCH_BLOCKED_TEXT = re.compile(
    r"\[WinError 1920\]|0x80070780|\bThe file cannot be accessed by the system",
    re.IGNORECASE,
)
#: Each quote kind alone, so a path quoted inside another quote (a ``repr``) is found too.
_QUOTE_KINDS = tuple(
    re.compile(f"{a}([^{b}\r\n]+){b}") for a, b in (("'", "'"), ('"', '"'), ("‘", "’"), ("“", "”"))
)
#: The token right before an OS error text ("bash: line 1: /p: Read-only file system").
_BEFORE_STRERROR = re.compile(
    r"(\S+): (?:permission denied|read-only file system|operation not permitted|access is denied)",
    re.IGNORECASE,
)
#: PowerShell's CategoryInfo target, ``(C:\\path\\file.csv:FileInfo)``: the denied path in
#: any UI language, next to the ``UnauthorizedAccessException`` name.
_CATEGORY_TARGET = re.compile(r"\((?P<path>[A-Za-z]:\\[^:()\r\n]+):\w+\)")
_TRIM = "'\"‘’“”()[]{}<>,;"
#: Bound on the stderr scanned (a denial is a short line; a huge stream is mostly output).
_MAX_SCAN_CHARS = 200_000


@dataclass(frozen=True)
class BoundaryDiagnosis:
    """One sandbox-boundary diagnosis: the typed ``boundary`` field of a confined result.

    ``paths`` are the denied paths outside the territory; ``request_roots`` the folders to
    ask for (the nearest existing parent of each); ``message`` plain instructions to the
    model, generated from the diagnosis so it always names the real paths. ``signature``
    names the denial-table row that matched (``EACCES``, ``ERROR_ACCESS_DENIED``, ...).
    """

    kind: str
    confidence: str
    mechanism: str
    paths: tuple[str, ...] = ()
    request_roots: tuple[str, ...] = ()
    message: str = ""
    signature: str = ""

    def to_payload(self) -> dict[str, Any]:
        """The ``boundary`` field as it appears on a tool result."""
        return {
            "kind": self.kind,
            "confidence": self.confidence,
            "mechanism": self.mechanism,
            "paths": list(self.paths),
            "request_roots": list(self.request_roots),
            "message": self.message,
            "signature": self.signature,
        }

    @classmethod
    def from_payload(cls, payload: Any) -> BoundaryDiagnosis | None:
        """Read a ``boundary`` field back; ``None`` when it is not one."""
        if not isinstance(payload, Mapping) or payload.get("kind") not in (
            KIND_WRITE_DENIED,
            rd.KIND_READ_DENIED,
            KIND_ELEVATION_REQUIRED,
            KIND_PRIVILEGE_DENIED,
            KIND_LAUNCH_BLOCKED,
            KIND_FENCE_START_FAILED,
        ):
            return None
        return cls(
            kind=str(payload["kind"]),
            confidence=str(payload.get("confidence") or POSSIBLE),
            mechanism=str(payload.get("mechanism") or ""),
            paths=tuple(str(p) for p in payload.get("paths") or ()),
            request_roots=tuple(str(p) for p in payload.get("request_roots") or ()),
            message=str(payload.get("message") or ""),
            signature=str(payload.get("signature") or ""),
        )


@dataclass(frozen=True)
class _Flavor:
    """How paths read on the platform the denial came from."""

    windows: bool
    native: bool  # the paths are on this host's own filesystem
    pure: type[PurePath]

    def absolute(self, text: str) -> bool:
        return self.pure(text).is_absolute() or (self.windows and text.startswith("\\\\"))


def _flavor(platform: str) -> _Flavor:
    windows = platform.startswith("win")
    return _Flavor(
        windows=windows,
        native=windows == (os.name == "nt"),
        pure=PureWindowsPath if windows else PurePosixPath,
    )


def diagnose_boundary(
    *,
    exit_code: int | None,
    stderr: str,
    command: str | None,
    cwd: Path | str | None,
    write_roots: Sequence[Path | str],
    mechanism: str,
    platform: str = sys.platform,
    seam: Seam = "shell",
    narrowed: bool = False,
    stdout: str = "",
    began: float | None = None,
) -> BoundaryDiagnosis | None:
    """Diagnose one failed confined call; ``None`` when the fence did not cause it.

    ``write_roots`` must be the roots the seam gave the fence, so the diagnosis can never
    disagree with the territory that was enforced. ``mechanism`` is the fence that ran
    (``none`` on the floor, which never yields a diagnosis). ``seam`` picks the retry the
    message names: a shell command retries with ``access_paths``; a script or another
    tool asks for the folder through a shell call, since only the shell declares paths.
    ``narrowed`` says the territory was cut down for this call (plan mode, a read-only
    task, a workflow step's own folder), where no folder grant widens it, so the message
    names the folders the call may write instead of a retry. An exit code of 0 is no
    failure and gets nothing but the reads the fence kept it from (:func:`_kept_reads`).
    ``stdout`` is looked at for those alone, since a command may send its errors there.
    ``began`` is when the fence was composed, for a program that runs for long.
    """
    if not mechanism or mechanism == "none":
        return None
    text = _of_programs((stderr or "")[-_MAX_SCAN_CHARS:])
    flavor = _flavor(platform)
    printed = _of_programs((stdout or "")[-_MAX_SCAN_CHARS:])
    if exit_code != 0 and not printed.strip():
        first = next((line for line in text.splitlines() if line.strip()), "")
        if failed := _fence_failure(first, command or "", mechanism):
            return failed
    said = f"{text}\n{printed}"
    kept = _kept_reads(said, command or "", cwd, write_roots, mechanism, flavor, seam)
    if kept is not None and kept.confidence == CONFIRMED:
        return kept
    if flavor.native and exit_code != 0 and (programs := rd.unreadable_programs(said)):
        roots = _dedupe(_ask_for(p, platform) for p in programs if rd.asked_for(p))
        return BoundaryDiagnosis(
            kind=rd.KIND_READ_DENIED,
            confidence=CONFIRMED,
            mechanism=mechanism,
            paths=tuple(programs),
            request_roots=tuple(roots),
            message=rd.programs_message(programs, roots, seam=seam),
            signature=PROGRAM_UNREADABLE,
        )
    if flavor.native and (missed := rd.missed_sign_ins(said, command or "", failed=exit_code != 0)):
        return BoundaryDiagnosis(
            kind=rd.KIND_READ_DENIED,
            confidence=CONFIRMED,
            mechanism=mechanism,
            paths=tuple(missed),
            request_roots=tuple(missed),
            message=rd.missed_message(missed, seam=seam),
            signature=SIGN_IN_MISSED,
        )
    if kept is not None:
        return kept
    if exit_code == 0:
        return None
    if exit_code == ELEVATION_EXIT_CODE or _ELEVATION_TEXT.search(text):
        return BoundaryDiagnosis(
            kind=KIND_ELEVATION_REQUIRED,
            confidence=CONFIRMED,
            mechanism=mechanism,
            message=_elevation_message(platform),
            signature="ERROR_ELEVATION_REQUIRED",
        )
    if platform.startswith("win") and _LAUNCH_BLOCKED_TEXT.search(text):
        return BoundaryDiagnosis(
            kind=KIND_LAUNCH_BLOCKED,
            confidence=CONFIRMED,
            mechanism=mechanism,
            message=_launch_blocked_message(seam),
            signature="ERROR_CANT_ACCESS_FILE",
        )
    signature, lines = _denial_lines(unwrapped(text) if platform.startswith("win") else text)
    if not signature:
        return None
    candidates = _line_candidates(lines, flavor)
    if not candidates:
        return BoundaryDiagnosis(
            kind=KIND_WRITE_DENIED,
            confidence=POSSIBLE,
            mechanism=mechanism,
            message=_narrowed_message(write_roots, POSSIBLE)
            if narrowed
            else _possible_message(seam),
            signature=signature,
        )
    resolved = _dedupe(_resolve(c, cwd, flavor) for c in candidates)
    if closed := _plugin_places(resolved, write_roots, flavor):
        return BoundaryDiagnosis(
            kind=KIND_PLUGIN_PLACE,
            confidence=CONFIRMED,
            mechanism=mechanism,
            paths=tuple(closed),
            message=_plugin_place_message(closed, seam),
            signature=signature,
        )
    outside = [p for p in resolved if not within_roots(p, write_roots, platform=platform)]
    newer = [p for p in outside if began is not None and rd.made_since(p, began)]
    if newer and seam == "script" and sys.platform.startswith("linux"):
        return BoundaryDiagnosis(
            kind=rd.KIND_READ_DENIED,
            confidence=POSSIBLE,
            mechanism=mechanism,
            paths=tuple(newer),
            message=rd.made_since_message(newer),
            signature=signature,
        )
    blocked = [p for p in outside if _person_could_write(p, flavor) and _grantable(p, flavor)]
    unread = rd.unreadable(outside, write_roots) if flavor.native else []
    blocked = [p for p in unread if _grantable(p, flavor)] or blocked  # reading off: ask
    if not blocked:
        inside = [p for p in resolved if p not in outside]
        privileged = [p for p in inside if _account_may_write(p, flavor)]
        if privileged and not narrowed:
            return BoundaryDiagnosis(
                kind=KIND_PRIVILEGE_DENIED,
                confidence=POSSIBLE,
                mechanism=mechanism,
                paths=tuple(privileged),
                message=_privilege_message(privileged, seam),
                signature=signature,
            )
        return None  # an ordinary permission error inside the territory, or outside the fence
    if narrowed:
        return BoundaryDiagnosis(
            kind=KIND_WRITE_DENIED,
            confidence=CONFIRMED,
            mechanism=mechanism,
            paths=tuple(blocked),
            message=_narrowed_message(write_roots, CONFIRMED),
            signature=signature,
        )
    reading = blocked[0] in unread
    roots = _dedupe(
        _ask_for(p, platform) if reading else nearest_existing_parent(p, platform=platform)
        for p in blocked
    )
    return BoundaryDiagnosis(
        kind=rd.KIND_READ_DENIED if reading else KIND_WRITE_DENIED,
        confidence=CONFIRMED,
        mechanism=mechanism,
        paths=tuple(blocked),
        request_roots=tuple(roots),
        message=(rd.read_denied_message if reading else write_denied_message)(roots, seam=seam),
        signature=signature,
    )


def diagnose_confined(
    confinement: Any,
    *,
    exit_code: int | None,
    stderr: str,
    command: str | None,
    cwd: Path | str | None,
    seam: Seam = "shell",
    narrowed: bool | None = None,
    stdout: str = "",
) -> dict[str, Any] | None:
    """The ``boundary`` payload for a seam holding its spawn's ``SandboxResult``.

    Reads the mechanism and the write roots the seam gave :func:`sandbox.wrap_confined`
    (``details["write_roots"]``) from ``confinement``; ``None`` when there is nothing.
    ``narrowed`` defaults to the active tool scope (a read-only task or a workflow step's
    folder, the narrowing :func:`sandbox_roots.effective_write_roots` applied).
    """
    if confinement is None or not getattr(confinement, "active", False):
        return None
    details = getattr(confinement, "details", None) or {}
    diagnosis = diagnose_boundary(
        exit_code=exit_code,
        stderr=stderr,
        command=command,
        cwd=cwd,
        write_roots=tuple(details.get("write_roots") or ()),
        mechanism=str(getattr(confinement, "mechanism", "") or ""),
        seam=seam,
        narrowed=_scope_narrowed() if narrowed is None else narrowed,
        stdout=stdout,
        began=details.get("composed_at"),
    )
    return diagnosis.to_payload() if diagnosis is not None else None


#: The ``signature`` of a diagnosis made from a call's declared write targets, not its text.
WRITE_TARGET_SIGNATURE = "write_target_outside_territory"


def diagnose_write_targets(
    targets: Sequence[Path | str],
    *,
    write_roots: Sequence[Path | str],
    mechanism: str,
    platform: str = sys.platform,
    seam: Seam = "tool",
) -> BoundaryDiagnosis | None:
    """Diagnose a failed confined call from the local paths it was asked to write.

    A confined stdio MCP server reports its failures as prose, which may describe anything:
    a remote host's ``Permission denied`` reads like a fenced write. This diagnosis reads no
    text. It needs a fence that ran (``mechanism`` not ``none``) and absolute local
    ``targets`` the call's arguments name as writes; only targets outside ``write_roots``
    that the person's own account could write stay. ``None`` when none does.
    """
    if not mechanism or mechanism == "none":
        return None
    flavor = _flavor(platform)
    absolute = [str(t) for t in targets if str(t) and flavor.absolute(str(t))]
    resolved = _dedupe(_resolve(t, None, flavor) for t in absolute)
    outside = [p for p in resolved if not within_roots(p, write_roots, platform=platform)]
    blocked = [p for p in outside if _person_could_write(p, flavor) and _grantable(p, flavor)]
    if not blocked:
        return None
    roots = _dedupe(nearest_existing_parent(p, platform=platform) for p in blocked)
    return BoundaryDiagnosis(
        kind=KIND_WRITE_DENIED,
        confidence=CONFIRMED,
        mechanism=mechanism,
        paths=tuple(blocked),
        request_roots=tuple(roots),
        message=write_denied_message(roots, seam=seam),
        signature=WRITE_TARGET_SIGNATURE,
    )


def diagnose_server_sign_in(
    text: str, *, mechanism: str, of_plugin: bool
) -> BoundaryDiagnosis | None:
    """Diagnose a failed call of a confined MCP server whose error names a closed sign-in.

    The one thing read from such an error: a line that says a path was refused or is missing,
    where the path exists on this computer and is a key or sign-in of the person's that is
    closed to the server. To a plugin's server (``of_plugin``) each is, whatever the rules say.
    A server whose fence did not start says that instead.
    """
    flavor = _flavor(sys.platform)
    found: list[str] = []
    for line in _of_programs(text[-_MAX_SCAN_CHARS:]).splitlines():
        if failed := _fence_failure(line, "", mechanism):
            return failed
        if _MISSING.search(line) or any(p.search(line) for _, p in DENIAL_SIGNATURES):
            names = [*_quoted(line), *(word.strip(_TRIM + ":") for word in line.split())]
            found += [_resolve(name, None, flavor) for name in names if _absolute(name, flavor)]
    closed = [
        path
        for path in _dedupe(found)
        if os.path.exists(path) and rd.closed_sign_in(path, of_plugin=of_plugin)
    ]
    if not closed:
        return None
    return BoundaryDiagnosis(
        kind=rd.KIND_READ_DENIED,
        confidence=POSSIBLE,
        mechanism=mechanism,
        paths=tuple(closed),
        message=rd.server_message(closed, of_plugin=of_plugin),
        signature=SIGN_IN_MISSED,
    )


def _absolute(name: str, flavor: _Flavor) -> bool:
    return bool(name) and (flavor.absolute(name) or name.startswith("~"))


def _scope_narrowed() -> bool:
    from clio_agent.tools.write_scope import (  # noqa: PLC0415 - avoid import cycle
        active_tool_read_only,
        active_tool_write_root,
    )

    return active_tool_read_only() or active_tool_write_root() is not None


def hedged(diagnosis: BoundaryDiagnosis, seam: Seam = "tool") -> BoundaryDiagnosis:
    """The same diagnosis at ``possible`` confidence (roots recomputed, not the seam's)."""
    if diagnosis.confidence == POSSIBLE or diagnosis.kind != KIND_WRITE_DENIED:
        return diagnosis
    return BoundaryDiagnosis(
        kind=diagnosis.kind,
        confidence=POSSIBLE,
        mechanism=diagnosis.mechanism,
        paths=diagnosis.paths,
        request_roots=diagnosis.request_roots,
        message=_possible_message(seam, diagnosis.request_roots),
        signature=diagnosis.signature,
    )


# --------------------------------------------------------------------------- #
# Territory: the same normalization the fence's roots get.                     #
# --------------------------------------------------------------------------- #


def within_roots(
    path: Path | str, roots: Sequence[Path | str], *, platform: str = sys.platform
) -> bool:
    """Whether ``path`` lies inside any of ``roots`` (symlinks resolved on this host).

    Paths from another platform's flavor (a Windows denial read on a POSIX test host) are
    compared lexically, case-insensitively for Windows.
    """
    flavor = _flavor(platform)
    if flavor.native:
        target = _resolved(Path(path))
        return any(target.is_relative_to(_resolved(Path(root))) for root in roots)
    pure = flavor.pure(str(path))
    return any(pure.is_relative_to(flavor.pure(str(root))) for root in roots)


def nearest_existing_parent(path: str, *, platform: str = sys.platform) -> str:
    """The folder to ask for: ``path`` itself when it is a directory, else its nearest
    existing parent (a grant on a path that does not exist widens nothing). On this host
    it is the canonical folder (symlinks resolved), the form a grant is applied to, so two
    spellings of one folder ask once. Off this host's flavor, or when nothing exists, the
    immediate parent."""
    flavor = _flavor(platform)
    pure = flavor.pure(path)
    if flavor.native:
        for candidate in (Path(path), *Path(path).parents):
            if _is_dir(candidate):
                return str(_resolved(candidate))
    return str(pure.parent)


def _grantable(path: str, flavor: _Flavor) -> bool:
    """Whether a folder grant could open ``path``: a path a Block read rule names, or one a
    connected source excludes, stays closed whatever the person allows."""
    if not flavor.native:
        return True
    from clio_agent.runtime.storage_access import storage_access_roots  # noqa: PLC0415

    try:
        _read_only, private = storage_access_roots()
    except PermissionError:
        return True  # an unreadable source ledger: the grant path refuses it on its own
    target = _resolved(Path(path))
    if plugin_places.place_of(target) is not None:
        return False  # a plugin is changed with make_plugin, not by opening its folder
    return not rd.blocked(target) and not any(target.is_relative_to(r) for r in private)


def _plugin_places(paths: Sequence[str], roots: Sequence[Path | str], flavor: _Flavor) -> list[str]:
    """Those of ``paths`` where plugins and trust live."""
    if not flavor.native:
        return []
    return [path for path in paths if plugin_places.place_of(path, roots) is not None]


def _resolved(path: Path) -> Path:
    try:
        return path.expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return path


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _person_could_write(path: str, flavor: _Flavor) -> bool:
    """Whether the server's own account may write there (POSIX on this host only).

    The fence confines the child, never the server, so a folder the server could not write
    either is an ordinary file permission (``/etc``) that no grant would fix. Windows
    ``os.access`` ignores ACLs, so there every candidate stays.
    """
    if not flavor.native or flavor.windows:
        return True
    parent = Path(nearest_existing_parent(path))
    return not _is_dir(parent) or os.access(parent, os.W_OK)


def _server_is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _account_may_write(path: str, flavor: _Flavor) -> bool:
    """Whether the server, running as root, may write this path its child could not.

    A root server may write files another account owns; its sandboxed child runs without
    those privileges. A server running as an ordinary account gives its child the same
    rights, so a denial inside the territory there is an ordinary permission error.
    Windows' ``os.access`` ignores ACLs, so nothing is claimed there.
    """
    if not flavor.native or flavor.windows or not _server_is_root():
        return False
    target = Path(path)
    if not target.exists():
        target = Path(nearest_existing_parent(path))
    return os.access(target, os.W_OK)


def _of_programs(text: str) -> str:
    """``text`` without what CLIO's own helpers and Codex say about themselves."""
    return "".join(
        line for line in text.splitlines(keepends=True) if not _OWN_NOTICE.match(line.lstrip())
    )


def fence_start_failure(said: str) -> str:
    """A sentence for the person when ``said``, all a program wrote, is the fence saying that it
    did not start; ``""`` when the program ran."""
    first = next((line.strip() for line in _of_programs(said).splitlines() if line.strip()), "")
    if not any(pattern.match(first) for _, pattern in _FENCE_FAILURES):
        return ""
    return f"CLIO's sandbox did not start, so the program never ran. It said: {first[:400]}"


def _fence_failure(line: str, command: str, mechanism: str) -> BoundaryDiagnosis | None:
    """The diagnosis when ``line`` is the fence saying that it did not start."""
    line = line.strip()
    reason = next((name for name, said in _FENCE_FAILURES if said.match(line)), "")
    if not reason or (line.startswith("bwrap: ") and _USES_BWRAP.search(command)):
        return None
    return BoundaryDiagnosis(
        kind=KIND_FENCE_START_FAILED,
        confidence=CONFIRMED,
        mechanism=mechanism,
        message=_fence_failed_message(line),
        signature=reason,
    )


def _kept_reads(
    text: str,
    command: str,
    cwd: Path | str | None,
    write_roots: Sequence[Path | str],
    mechanism: str,
    flavor: _Flavor,
    seam: Seam,
) -> BoundaryDiagnosis | None:
    """The reads the fence kept the command from, by what its programs printed.

    A closed path reads as denied, or as missing: the Linux fence shows an empty folder in
    its place. Only a path that exists on this host and that the person would be asked about
    counts, so a file that is really missing is never taken for a sandbox block. The exit
    code does not matter: the last part of a command line may succeed after an earlier one
    was refused.

    A path the command asked for is ``confirmed``, and the person is asked. One it only came
    across (a search of the whole disk) is ``possible``: the model is told, nobody is asked.
    So is a folder beside a file the person already answered about for this command. A key or
    sign-in that a program looked up by itself, as ssh does, is ``confirmed``: the command
    names no folder around it.
    """
    if not flavor.native:
        return None
    from clio_agent.runtime.command_paths import named_paths, unplaced_names  # noqa: PLC0415

    named: list[str] = []
    for line in text.splitlines():
        if not (_MISSING.search(line) or any(p.search(line) for _, p in DENIAL_SIGNATURES)):
            continue
        named += [q for q in _quoted(line) if _path_like(q, flavor, quoted=True)]
        named += [m.group(1).strip(_TRIM) for m in _BEFORE_MISSING.finditer(line)]
        named += _line_candidates([line], flavor)
    if not named:
        return None
    # A relative name in the output is from wherever the command had moved to.
    mentioned = named_paths(command, cwd or "/")
    bases = [cwd, *(path for path in mentioned if _is_dir(path))]
    paths = _dedupe(_resolve(name, base, flavor) for name in _dedupe(named) for base in bases)
    kept = [p for p in paths if os.path.exists(p) and rd.unreadable([p], write_roots)]
    if not kept:
        return None
    unplaced = unplaced_names(command, cwd or "/")
    asked_for = {str(_resolved(path)) for path in mentioned}
    answered = any(rd.opened_by_answer(path) for path in mentioned)
    wanted = [
        p
        for p in kept
        if (str(_resolved(Path(p))) in asked_for or Path(p).name in unplaced)
        and not (answered and _is_dir(Path(p)))
    ]
    roots = _dedupe(_ask_for(path, sys.platform) for path in wanted)
    searched = [_resolved(path) for path in (*mentioned, Path(cwd or "/"))]
    for path in kept:
        folder = rd.sign_in_folder(path)
        if folder and path not in wanted and not any(_around(s, path) for s in searched):
            wanted.append(path)
            roots = _dedupe((*roots, folder))
    return BoundaryDiagnosis(
        kind=rd.KIND_READ_DENIED,
        confidence=CONFIRMED if wanted else POSSIBLE,
        mechanism=mechanism,
        paths=tuple(wanted or kept),
        request_roots=tuple(roots),
        message=rd.read_denied_message(roots, seam=seam)
        if wanted
        else rd.passed_over_message(kept),
        signature="ENOENT" if _MISSING.search(text) else "EACCES",
    )


def _around(folder: Path, path: str) -> bool:
    return _resolved(Path(path)).is_relative_to(folder)


def _ask_for(path: str, platform: str) -> str:
    """What to ask the person about to read ``path``: itself when a rule names it, else its
    folder."""
    if rd.asked_for(path):
        return str(_resolved(Path(path)))
    return nearest_existing_parent(path, platform=platform)


def _privilege_message(paths: Sequence[str], seam: Seam) -> str:
    where = "this command" if seam == "shell" else "this step"
    return (
        f"The sandbox blocked {where} inside folders it may already write "
        f"({_folders(paths)}): commands run there without this account's full privileges, "
        "so allowing more folders will not help. If the step really needs it (installing "
        "system software, changing files another account owns), call shell_bash again with "
        "outside_sandbox=true and an access_reason: CLIO shows the person the exact command "
        "and runs it outside the sandbox only if they allow. Never ask for a password."
    )


# --------------------------------------------------------------------------- #
# Signatures and candidate paths.                                              #
# --------------------------------------------------------------------------- #


def _denial_lines(text: str) -> tuple[str, list[str]]:
    """The first matching signature's name and every line that matches any signature."""
    first = ""
    lines: list[str] = []
    for line in text.splitlines():
        for name, pattern in DENIAL_SIGNATURES:
            if pattern.search(line):
                first = first or name
                lines.append(line)
                break
    return first, lines


def _line_candidates(lines: Sequence[str], flavor: _Flavor) -> list[str]:
    """Paths named in the denial lines: an explicit path group, quoted text, then the
    token right before the OS error text."""
    found: list[str] = []
    for line in lines:
        for _name, pattern in DENIAL_SIGNATURES:
            match = pattern.search(line)
            if match and "path" in pattern.groupindex:
                found.append(match.group("path"))
        found.extend(q for q in _quoted(line) if _path_like(q, flavor, quoted=True))
        if flavor.windows:
            found.extend(m.group("path") for m in _CATEGORY_TARGET.finditer(line))
    if not found:
        for line in lines:
            for match in _BEFORE_STRERROR.finditer(line):
                token = match.group(1).strip(_TRIM)
                if _path_like(token, flavor, quoted=False):
                    found.append(token)
    if not found and not flavor.windows:
        # A tool that names the path earlier in the line ("Problem unlinking the file
        # /var/lib/apt/... - PrepareFiles (13: Permission denied)"): absolute paths only.
        for line in lines:
            for place, token in enumerate(line.split()):
                if place == 0 and token.endswith(":"):
                    continue  # the program that says it
                token = token.strip(_TRIM).rstrip(":")
                if token.startswith("/") and _path_like(token, flavor, quoted=False):
                    found.append(token)
    return found


def _quoted(text: str) -> list[str]:
    return [m.group(1) for kind in _QUOTE_KINDS for m in kind.finditer(text)]


def _path_like(token: str, flavor: _Flavor, *, quoted: bool) -> bool:
    if not token or "://" in token or len(token) > 1024 or token.startswith("-"):
        return False
    if flavor.absolute(token) or token.startswith("~"):
        return True
    if " " in token:
        return False
    separators = ("/", "\\") if flavor.windows else ("/",)
    if any(sep in token for sep in separators):
        return True
    return quoted and bool(re.fullmatch(r"[^/\\]+\.\w{1,8}", token))


def _resolve(candidate: str, cwd: Path | str | None, flavor: _Flavor) -> str:
    text = candidate
    if text.startswith("~") and flavor.native:
        text = str(Path(text).expanduser())
    if flavor.absolute(text) or cwd is None:
        return str(flavor.pure(text))
    return str(flavor.pure(str(cwd)) / text)


def _dedupe(items: Any) -> list[str]:
    seen: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.append(item)
    return seen


# --------------------------------------------------------------------------- #
# Messages: plain instructions to the model.                                   #
# --------------------------------------------------------------------------- #


def _folders(roots: Sequence[str]) -> str:
    if len(roots) == 1:
        return f"{roots[0]} is not a permitted folder"
    return f"{', '.join(roots[:-1])} and {roots[-1]} are not permitted folders"


def write_denied_message(roots: Sequence[str], *, seam: Seam = "shell") -> str:
    """What the model reads when the fence blocked a write: the folders and the retry."""
    access = f"access_paths={json.dumps(list(roots))}"
    if seam == "shell":
        retry = f"Run the command again with {access} and an access_reason"
    else:
        retry = (
            f"Scripts cannot ask for folders: do this write with a shell_bash call that "
            f"declares {access} and an access_reason"
        )
    return (
        f"CLIO's sandbox blocked this write. {_folders(roots)}. {retry}; CLIO will ask the "
        "person to approve the folder first. Check whether the command partly ran before "
        "retrying."
    )


def _plugin_place_message(paths: Sequence[str], seam: Seam) -> str:
    """What the model reads when it tried to write where plugins and trust live."""
    retry = "Run this command again" if seam == "shell" else "Run it as a shell_bash call"
    return (
        f"CLIO's sandbox keeps commands from changing {', '.join(paths)}: plugins, CLIO's settings "
        "and the records of what the person trusted are there. Change a plugin with make_plugin, "
        f"which shows the person the change. {retry} with outside_sandbox and an access_reason "
        "only if the request cannot be done that way: the person is asked about that command."
    )


def _possible_message(seam: Seam, roots: Sequence[str] = ()) -> str:
    if roots:
        return (
            f"This failure may have been caused by CLIO's sandbox: {_folders(roots)}. If "
            f"this call writes there, request it by calling shell_bash with access_paths="
            f"{json.dumps(list(roots))} and an access_reason; CLIO will ask the person to "
            "approve the folder first."
        )
    where = "the command" if seam == "shell" else "the script" if seam == "script" else "it"
    return (
        "This failure may have been caused by CLIO's sandbox, but CLIO couldn't tell which "
        f"path was blocked. If {where} writes outside the workspace, retry with access_paths "
        "naming that folder."
    )


def _narrowed_message(write_roots: Sequence[Path | str], confidence: str) -> str:
    folders = ", ".join(str(root) for root in write_roots) or "no folder"
    lead = (
        "CLIO's sandbox blocked this write"
        if confidence == CONFIRMED
        else "This failure may have been caused by CLIO's sandbox"
    )
    return (
        f"{lead}. This call may write only in {folders} (plan mode, a read-only task or a "
        "workflow step's own folder), and a folder grant does not widen that. Write inside "
        "those folders instead."
    )


def _launch_blocked_message(seam: Seam) -> str:
    retry = (
        "call shell_bash again with outside_sandbox=true and an access_reason"
        if seam == "shell"
        else "run it with a shell_bash call that sets outside_sandbox=true and an access_reason"
    )
    return (
        "CLIO's sandbox could not start this program: on Windows a packaged app (installed "
        "from the Microsoft Store or as an MSIX package, such as winget) starts only outside "
        f"the sandbox, and no folder grant changes that. If the step needs it, {retry}: CLIO "
        "shows the person the exact command and runs it outside the sandbox only if they "
        "allow. Don't work around it another way; if they decline, give them the exact "
        "command to run themselves."
    )


def _fence_failed_message(line: str) -> str:
    return (
        f"CLIO's sandbox did not start, so nothing of this ran. It said: {line[:400]}\n"
        "No file was refused and no access is missing: do not ask for a folder, and do not "
        "report a file as blocked or missing because of this. Make the same call once more. "
        "If it fails the same way, tell the person that CLIO's sandbox does not start, and "
        "what it said; a mistake in their own config.toml of Codex is theirs to correct."
    )


def _elevation_message(platform: str = sys.platform) -> str:
    """Administrator rights go through the person twice: CLIO's card, then the OS's own
    prompt, which takes any password itself. CLIO never sees a password."""
    ask = (
        "This needs administrator rights, which no folder grant gives. Call shell_bash again "
        "with outside_sandbox=true and an access_reason: CLIO asks the person first, then runs "
        "the command outside the sandbox"
    )
    if platform.startswith("win"):
        how = ", and Windows shows them its own approval prompt (UAC)."
    elif platform == "darwin":
        how = (
            ' wrapped as osascript -e \'do shell script "<command>" with administrator '
            "privileges', and macOS asks them for their password in its own dialog. Don't use "
            "sudo: a sandboxed command has no terminal to type into."
        )
    else:
        how = (
            " wrapped as pkexec <command>, and the system asks them to authenticate in its own "
            "dialog. Where there is no graphical session, give the person the exact sudo "
            "command to run in their own terminal instead."
        )
    return (
        f"{ask}{how} If they decline, tell them the exact command or file to run themselves. "
        "Never ask for a password in the conversation and don't try other ways to elevate."
    )


# --------------------------------------------------------------------------- #
# The model lane for a seam that cannot attach the field itself (stdio MCP).   #
# --------------------------------------------------------------------------- #

_CALL_BOUNDARY: ContextVar[tuple[str, BoundaryDiagnosis] | None] = ContextVar(
    "call_boundary", default=None
)


def publish_call_boundary(call_id: str, diagnosis: BoundaryDiagnosis) -> None:
    """Publish a diagnosis made after the call (a stdio MCP server's error) for the model
    observation of ``call_id``, as the artifact identity is published."""
    _CALL_BOUNDARY.set((str(call_id or ""), diagnosis))


def take_call_boundary(call_id: str) -> BoundaryDiagnosis | None:
    """Read and clear the diagnosis published for ``call_id`` (consume-once)."""
    published = _CALL_BOUNDARY.get()
    _CALL_BOUNDARY.set(None)
    if not published or not call_id or published[0] != str(call_id):
        return None
    return published[1]


def result_boundary(result: Any) -> BoundaryDiagnosis | None:
    """The ``boundary`` field a confined seam attached to ``result`` (top level, or in an
    MCP result's structured content); ``None`` when there is none."""
    if not isinstance(result, Mapping):
        return None
    found = BoundaryDiagnosis.from_payload(result.get("boundary"))
    if found is not None:
        return found
    for key in ("structuredContent", "structured_content"):
        nested = result.get(key)
        if isinstance(nested, Mapping):
            found = BoundaryDiagnosis.from_payload(nested.get("boundary"))
            if found is not None:
                return found
    return None


def result_text(result: Any, *, _depth: int = 0) -> str:
    """The string leaves of a (nested) tool result joined by lines, bounded in depth."""
    if isinstance(result, str):
        return result
    if _depth > 6:
        return ""
    if isinstance(result, Mapping):
        values: Any = result.values()
    elif isinstance(result, (list, tuple)):
        values = result
    else:
        return ""
    parts = (result_text(value, _depth=_depth + 1) for value in values)
    return "\n".join(part for part in parts if part)


__all__ = [
    "CONFIRMED",
    "DENIAL_SIGNATURES",
    "ELEVATION_EXIT_CODE",
    "FENCE_CONFIGURATION",
    "FENCE_HELPER",
    "FENCE_SETUP",
    "KIND_ELEVATION_REQUIRED",
    "KIND_FENCE_START_FAILED",
    "KIND_LAUNCH_BLOCKED",
    "KIND_WRITE_DENIED",
    "POSSIBLE",
    "SIGN_IN_MISSED",
    "WRITE_TARGET_SIGNATURE",
    "BoundaryDiagnosis",
    "diagnose_boundary",
    "diagnose_confined",
    "diagnose_server_sign_in",
    "diagnose_write_targets",
    "fence_start_failure",
    "hedged",
    "nearest_existing_parent",
    "publish_call_boundary",
    "result_boundary",
    "result_text",
    "take_call_boundary",
    "within_roots",
    "write_denied_message",
]
