"""A plugin's process in a Windows AppContainer of its own, where Codex's fence has accounts.

Codex's accounts share the person's logon session, so they separate neither what two programs
read nor their memory. A container does both from its first instruction, and Windows gives it no
network (``docs/design/sdk/plugin-platform/windows-fence.md`` has the sources and measurements).

A container opens only what names one of its *capabilities*. CLIO gives each folder one entry for
a capability of its own, for reading or for writing, once; a launch then gets the capabilities of
the folders it may use. Nothing is denied, so nothing kept from one process is kept from another.
A process can so read what it is given here, and not the rest of the computer.

Windows keeps a container from its null device, ``NUL``. CLIO gives each program pipes for its
streams, so a program needs the device only when it opens it itself, as Git does at each start.
Python's library is fitted to that (``_container_site``); another program fails, and where CLIO
hands its output on, :func:`unfit_note` says what its message means.

:func:`check` tries a container at start; what it found is ``details["containers"]`` of the
sandbox's state. A program is tried there before it is used (:func:`settings_for`); one that does
not work stays in Codex's fence, and its launch's record says why.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from clio_agent.runtime import plugin_places, windows_entries, windows_linked_files
from clio_agent.runtime import windows_container_findings as findings
from clio_agent.runtime import windows_container_launch as launch
from clio_agent.runtime.acl_parallel import FALLBACK_ERRORS, FileLists
from clio_agent.runtime.read_rules import FenceReadSpec
from clio_agent.runtime.storage_access import storage_access_roots

logger = logging.getLogger(__name__)

#: Where the sandbox's state keeps what :func:`check` found.
KEY = "containers"
#: What :func:`check` has the container's program return where it cannot open ``NUL``.
_NO_NULL_DEVICE = 3
#: How a program says that it could not open it: Git and other programs of MSYS, ``cmd``, Node.
_NULL_REFUSED = re.compile(
    r"/dev/null\b.*(?:denied|EACCES)|(?:\\\\[.?]\\)?\bnul\b.*(?:denied|EACCES|EPERM)", re.IGNORECASE
)
NULL_DEVICE_NOTE = (
    "CLIO: this program opened NUL, Windows' null device, which Windows does not let a program in "
    "a container do. CLIO runs a plugin's programs in one. Give it a file of its own instead, or "
    "a program that does not open it."
)
#: How CLIO's own stand-in says it in a Node that cannot make a child's pipes there
#: (``_container_site/refused.cjs``).
_PIPES_REFUSED = "ERR_CLIO_CONTAINER_PIPES"
PIPES_NOTE = (
    "CLIO: this program gives a child process pipes, which its version of Node cannot do in a "
    "container, where CLIO runs a plugin's programs."
)
#: It is only Windows' own programs and a start: what takes longer is broken.
_CHECK_S = 30
_WRITE, _READ = "(OI)(CI)(M)", "(OI)(CI)(RX)"

#: Runs one ``icacls`` command: its exit code and what it printed.
Run = Callable[[list[str]], tuple[int, str]]


class Containers(StrEnum):
    """Whether plugin processes run in containers here, and why one did not."""

    usable = "containers_usable"
    #: A container could not be started.
    not_started = "container_not_started"
    #: A folder could not be given to it.
    not_given = "container_folder_not_given"
    #: Its program was tried in the container and does not work there.
    program_fails = "container_program_fails"
    #: CLIO knows no way to try such a program.
    program_untried = "container_program_untried"


class NotExpressible(Exception):
    """This launch cannot be put in a container; ``reason`` says why."""

    def __init__(self, reason: Containers, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


@dataclass(frozen=True)
class Plan:
    """What a container is given: each folder or file, for reading or for writing.

    ``shielded`` are the places inside those that are closed to it, or closed to its writes: an
    entry on the outer folder passes on to all in it, and Windows heeds no denial of a capability
    (measured), so these stop taking entries from above. One it may still read is in ``reads``.
    """

    reads: tuple[Path, ...]
    writes: tuple[Path, ...]
    shielded: tuple[Path, ...] = ()
    #: The folders it was given, those in another with an entry among them. Python's packages in
    #: one are opened by themselves (:mod:`.windows_linked_files`).
    given: tuple[Path, ...] = ()
    #: The variables its program needs there (:func:`settings_for`).
    settings: Mapping[str, str] = field(default_factory=dict)

    @property
    def entries(self) -> tuple[tuple[Path, bool], ...]:
        """Each path with an entry of its own, and whether it is for writing."""
        return (*((p, False) for p in self.reads), *((p, True) for p in self.writes))

    @property
    def capabilities(self) -> tuple[str, ...]:
        """The container's capabilities, one for each entry."""
        return tuple(dict.fromkeys(capability(path, write=w) for path, w in self.entries))


def capability(path: Path, *, write: bool) -> str:
    """The capability that opens ``path``, the same at every launch."""
    place = os.path.normcase(str(path))
    return launch.capability_sid(f"clio.fence.{'write' if write else 'read'}.{place}")


def plan(reads: FenceReadSpec, write_roots: Sequence[Path | str]) -> Plan:
    """The entries of a child that reads ``reads`` (the strict form of its rules) and writes
    ``write_roots``."""
    writes = _there([Path(root).resolve() for root in write_roots])
    given = _there([path.resolve() for path in (*map(Path, reads.roots), *_certificates())])
    read_only, closed = storage_access_roots()
    shut = [path for path in (*reads.denied, *reads.closes(closed)) if path not in given]
    places = plugin_places.closed_in(writes)
    opened = [path for _, inside in places for path in inside if not _in(path, shut)]
    kept_read = [*(place for place, _ in places), *read_only]
    around = [*given, *writes]
    shields = [
        place
        for place in dict.fromkeys((*kept_read, *shut))
        if place.exists() and place not in around and _in(place, around)
    ]
    may_read = [place for place in shields if place not in shut and not _in(place, shut)]

    def own_entry(path: Path, others: Sequence[Path]) -> bool:
        """Whether no entry around ``path`` reaches it: none is there, or a shield is nearer."""
        over = max(
            (len(o.parts) for o in others if o != path and path.is_relative_to(o)), default=0
        )
        held = max((len(s.parts) for s in shields if path.is_relative_to(s)), default=0)
        return held >= over

    writes = [path for path in _there([*writes, *opened]) if own_entry(path, [*writes, *opened])]
    wanted = [
        path
        for path in dict.fromkeys((*given, *may_read))
        if path not in writes and (path in may_read or own_entry(path, [*given, *writes]))
    ]
    return Plan(tuple(wanted), tuple(writes), tuple(shields), tuple(given))


#: Variables that name the certificates a program trusts, which it must be able to read.
_CERTIFICATES = (
    *("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"),
    "NODE_EXTRA_CA_CERTS",
)


def _certificates() -> list[Path]:
    return [Path(value) for name in _CERTIFICATES if (value := os.environ.get(name))]


def _in(path: Path, roots: Sequence[Path]) -> bool:
    return any(path.is_relative_to(root) for root in roots)


def _there(paths: Sequence[Path]) -> list[Path]:
    return [path for path in dict.fromkeys(paths) if path.exists()]


def kit_folders() -> tuple[Path, ...]:
    """Where ``clio-kit`` keeps its servers' environments and what they write."""
    import platformdirs  # noqa: PLC0415 - only for a server

    from clio_agent import paths  # noqa: PLC0415 - import cycle

    cache = os.environ.get("CLIO_KIT_CACHE_DIR")
    found = (
        paths.kit_data_dir(),
        Path(cache) if cache else Path(platformdirs.user_cache_dir("clio-kit", appauthor=False)),
        Path(platformdirs.user_data_dir("clio-kit", appauthor=False)),
        Path.home() / ".cache" / "clio-kit",
    )
    return tuple(dict.fromkeys(path.resolve() for path in found if path.is_dir()))


_LOCK = threading.Lock()
#: What has its entry, as the folder or file it was then.
_GIVEN: dict[tuple[Path, bool], tuple[int, int]] = {}
#: The places that take no entry from above any more, in the same way.
_SHIELDED: dict[Path, tuple[int, int]] = {}
#: The folders of stored sign-ins handed to a program, with the entries of each.
_HANDED: dict[Path, set[tuple[str, bool]]] = {}


def give(wanted: Plan, handed: Sequence[Path] = (), run: Run | None = None) -> float:
    """Make the entries of ``wanted`` that are missing; the milliseconds it took.

    ``handed`` are its folders of stored sign-ins. Each file there is closed to all but CLIO's
    user by itself (:func:`.clear_secrets.private_file`), so each gets its entry by itself too,
    and again when CLIO renews it (:func:`restored`).

    Raises:
        NotExpressible: Windows refused one.
    """
    from clio_agent.runtime.sandbox_cli import _run_icacls  # noqa: PLC0415 - import cycle

    started, execute, made = time.perf_counter(), run or _run_icacls, 0
    with _LOCK:
        for place in wanted.shielded:  # before the folder around it gets its entry
            if _SHIELDED.get(place) != (identity := _identity(place)):
                made += 1
                _shield(place, execute)
                windows_entries.keep(place, shielded=True)
                _SHIELDED[place] = identity
        for path, write in wanted.entries:
            sid, identity = capability(path, write=write), _identity(path)
            if not write and _open_to_all(path):
                continue
            if _GIVEN.get((path, write)) != identity:
                # It is kept on the folder, so a later server finds it there.
                code, listed = execute(["icacls", str(path)])
                if code != 0 or sid not in listed:
                    made += 1
                    _entry(path, sid, write, execute)
                windows_entries.keep(path, [f"*{sid}"])
                _GIVEN[path, write] = identity
        for folder in wanted.given:
            around = [entry for entry in wanted.entries if folder.is_relative_to(entry[0])]
            if not around or windows_linked_files.packages_folder(folder) is None:
                continue
            if _open_to_all(folder):
                continue
            path, write = max(around, key=lambda entry: len(entry[0].parts))
            sid = capability(path, write=write)
            windows_entries.keep(folder, [f"*{sid}"], below=True)
            try:
                made += windows_linked_files.open_packages(folder, sid)
            except FALLBACK_ERRORS as exc:
                raise NotExpressible(Containers.not_given, f"packages in {folder}: {exc}") from exc
        for folder in (Path(folder).resolve() for folder in handed):
            around = [entry for entry in wanted.entries if folder.is_relative_to(entry[0])]
            if not around:
                continue
            path, write = max(around, key=lambda entry: len(entry[0].parts))
            sid = capability(path, write=write)
            _HANDED.setdefault(folder, set()).add((sid, write))
            for file in (f for f in folder.rglob("*") if f.is_file()):
                made += 1
                _entry(file, sid, write, execute)
    ms = (time.perf_counter() - started) * 1000
    logger.info("sandbox container given entries=%d ms=%.1f", made, ms)
    return round(ms, 1)


#: What of it every container may read, as Windows' own folders and installed programs.
_FOR_ALL: dict[Path, bool] = {}
_ALL_CONTAINERS = "S-1-15-2-1"


def _open_to_all(path: Path) -> bool:
    """Whether Windows lets every container read ``path``. CLIO could not change the list of such
    a folder either, which is mostly the system's."""
    if os.name != "nt":
        return False
    if path not in _FOR_ALL:
        try:
            _FOR_ALL[path] = FileLists().readable(str(path), _ALL_CONTAINERS, own=False)
        except FALLBACK_ERRORS:
            _FOR_ALL[path] = False
    return _FOR_ALL[path]


def restored(path: Path, run: Run | None = None) -> None:
    """Open ``path`` again to those it was handed to, after CLIO closed it to all but its user."""
    from clio_agent.runtime.sandbox_cli import _run_icacls  # noqa: PLC0415 - import cycle

    with _LOCK:
        for folder, keys in _HANDED.items():
            for sid, write in keys if path.is_relative_to(folder) else ():
                try:
                    _entry(path, sid, write, run or _run_icacls)
                except NotExpressible as exc:
                    logger.warning("sandbox sign-in not given reason=%s: %s", exc.reason, exc)


def _identity(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino


def _shield(place: Path, run: Run) -> None:
    """Keep what is there and take CLIO's entries of the folders around ``place`` off it.

    The list stays as it is for everyone else; only what comes from above is now its own.
    """
    code, said = run(["icacls", str(place), "/inheritance:d", "/Q"])
    around = [capability(p, write=w) for p in place.parents for w in (True, False)]
    if code == 0:
        code, listed = run(["icacls", str(place)])
        found = [f"*{sid}" for sid in around if sid in listed]
        if code == 0 and found:
            code, said = run(["icacls", str(place), "/remove:g", *found, "/Q"])
    if code != 0:
        raise NotExpressible(Containers.not_given, f"{place}: {said.strip()[:200]}")


def _entry(path: Path, sid: str, write: bool, run: Run) -> None:
    rights = _WRITE if write else _READ
    if not path.is_dir():
        rights = rights.removeprefix("(OI)(CI)")
    code, said = run(["icacls", str(path), "/grant", f"*{sid}:{rights}", "/Q"])
    if code != 0:
        raise NotExpressible(Containers.not_given, f"{path}: {said.strip()[:200]}")


_SITE = Path(launch.__file__).with_name("_container_site")
#: How CLIO tries a program in a container: what it needs there beyond starting. Python loads the
#: libraries every server uses, Node finds a script by its path and starts a child.
_TRIES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"python[\d.]*w?"), ("-I", "-c", "import asyncio, ctypes, ssl, subprocess")),
    (re.compile(r"node"), (str(_SITE / "try.cjs"),)),
    (re.compile(r"pwsh"), ("-NoProfile", "-Command", "Get-Date")),
    (re.compile(r"cmd"), ("/d", "/c", "exit 0")),
)
#: Node looks at each folder above a script, which it may not where they are others'. So it takes
#: a script's path as it is given.
NODE_AS_GIVEN = "--preserve-symlinks --preserve-symlinks-main"
#: Node 22 waits for ever for a child it gives pipes, since it may not make them where it does.
#: The first makes them where it may. The second, for a Node where that does not work, says so.
NODE_CHILD_PIPES = f'--require "{(_SITE / "child_pipes.cjs").as_posix()}"'
NODE_NO_CHILDREN = f'--require "{(_SITE / "no_children.cjs").as_posix()}"'
_NODE_SCRIPTS = frozenset({"", ".js", ".cjs", ".mjs", ".ts"})
#: Programs whose arguments are a program of their own.
_SHELLS = frozenset({"cmd", "pwsh", "powershell", "sh", "bash", "zsh"})
_WORDS = re.compile(r"[^\s;|&()<>\"'`=,]+")
#: What was found for a program: its variables, or why it does not work.
_TRIED: dict[tuple[str, int, int], dict[str, str] | str] = {}


def settings_for(argv: Sequence[str], capabilities: Sequence[str]) -> dict[str, str]:
    """The variables the command line ``argv`` needs to work in a container, from having tried
    its programs there: the first one, and for a shell those that its line names.

    Raises:
        NotExpressible: One does not work there, or CLIO has no way to try it.
    """
    if known_outside(argv):
        raise NotExpressible(Containers.program_fails, f"{argv[0]} needs what no container has")
    found = _settings(argv[0], capabilities)
    if Path(argv[0]).stem.lower() in _SHELLS:
        for word in _WORDS.findall(" ".join(argv[1:])):
            if shutil.which(word) or (Path(word).suffix and Path(word).is_file()):
                found = found | _settings(word, capabilities)
    if _lacks_pipes(found) and _may_start_others(argv):
        raise NotExpressible(
            Containers.program_fails,
            f"{argv[0]} runs code that starts programs, which it cannot give pipes in a container",
        )
    return found


def fits(argv: Sequence[str]) -> bool:
    """Whether CLIO runs ``argv`` in a container, from its name and what was found before, without
    a trial: what the plugin's card says before the person decides."""
    if known_outside(argv):
        return False
    programs = [argv[0]]
    if Path(argv[0]).stem.lower() in _SHELLS:
        programs += [word for word in _WORDS.findall(" ".join(argv[1:])) if shutil.which(word)]
    if not all(map(_may_work, programs)):
        return False
    return not any(map(_lacks_pipes, map(_found, programs))) or not _may_start_others(argv)


def _lacks_pipes(settings: Mapping[str, str]) -> bool:
    """Whether these are of a Node whose trial found that it cannot give a child pipes."""
    return NODE_NO_CHILDREN in settings.get("NODE_OPTIONS", "")


def _may_start_others(argv: Sequence[str]) -> bool:
    """Whether the script that ``argv`` runs may start a program, as far as its code tells. It is
    asked of a Node without pipes alone: there the call would fail, so it does not wait for one."""
    return any(
        file.suffix.lower() in _NODE_SCRIPTS and findings.mentions(file, b"child_process")
        for file in _known_as(argv)[1][1:]  # not Node itself
    )


def _found(program: str) -> Mapping[str, str]:
    """What the trial of ``program`` found that it needs, if it was tried and works."""
    found = os.path.normcase(_base_of(_python_of(Path(shutil.which(program) or program))))
    known = (said for (path, *_), said in _TRIED.items() if path == found)
    return next((said for said in known if isinstance(said, dict)), {})


def _may_work(program: str) -> bool:
    found = _python_of(Path(shutil.which(program) or program))
    known = any(pattern.fullmatch(found.stem.lower()) for pattern, _ in _TRIES)
    failed = any(
        Path(key[0]) == Path(os.path.normcase(found)) and isinstance(said, str)
        for key, said in _TRIED.items()
    )
    return known and not failed and found.suffix.lower() not in (".cmd", ".bat")


def known_outside(argv: Sequence[str]) -> bool:
    """Whether ``argv`` was seen to need what no container has, now or before CLIO started."""
    return findings.known(_known_as(argv)[0])


def known_as(argv: Sequence[str]) -> tuple[str, ...]:
    """What a finding about ``argv`` is kept by."""
    return _known_as(argv)[0]


def left(argv: Sequence[str], said: str, declared: Sequence[str] = ()) -> str:
    """:func:`unfit_note` on what a failed ``argv`` said. What a script starts is known only by
    running it, so CLIO keeps that (:mod:`.windows_container_findings`) and does not run it in a
    container again until it changes. ``declared`` is the line ``argv`` came from, as its card
    names it, where that is another."""
    if note := unfit_note(said):
        logger.warning("sandbox container left reason=%s: %s", Containers.program_fails, argv[0])
        line, files = _known_as(argv)
        findings.keep(line, files)
        if declared and (named := _known_as(declared)[0]) != line:
            findings.keep(named, files)
    return note


def stays(declared: Sequence[str]) -> None:
    """The line ``declared`` starts a program in a container now: another one, if it was seen to
    leave before."""
    findings.forget(_known_as(declared)[0])


def _known_as(argv: Sequence[str]) -> tuple[tuple[str, ...], list[Path]]:
    """What a finding about ``argv`` is kept by, and the files it is about. A program that runs a
    script is known by the two, whatever else it is given; a shell by its whole line."""
    program = Path(shutil.which(argv[0]) or argv[0])
    runs = _base_of(_python_of(program))
    itself = [] if runs == program.resolve() else [program]
    if Path(argv[0]).stem.lower() in _SHELLS:
        words = _WORDS.findall(" ".join(argv[1:]))
        named = [Path(shutil.which(word) or word) for word in words]
        return tuple(argv), [runs, *(file for file in named if file.is_file())]
    script = next((Path(word) for word in argv[1:] if Path(word).is_file()), None)
    if script is None:
        return tuple(argv), [runs, *itself]
    return (str(program), str(script)), [runs, *itself, script]


def _settings(program: str, capabilities: Sequence[str]) -> dict[str, str]:
    found = _python_of(Path(shutil.which(program) or program))
    name = found.stem.lower()
    arguments = next((rest for known, rest in _TRIES if known.fullmatch(name)), None)
    if arguments is None or not found.is_file() or found.suffix.lower() in (".cmd", ".bat"):
        raise NotExpressible(Containers.program_untried, f"{program} was not tried in a container")
    # An environment's Python is its base's: one trial is for all of them. CLIO's own needs none,
    # since the launcher runs it in every container.
    itself = _base_of(found)
    if itself == _base_of(Path(sys.executable)):
        return {}
    stat = itself.stat()
    key = (os.path.normcase(itself), stat.st_size, stat.st_mtime_ns)
    if key not in _TRIED:
        started = time.perf_counter()
        _TRIED[key] = _try(found, arguments, capabilities)
        ms = (time.perf_counter() - started) * 1000
        logger.info("sandbox container tried program=%s ms=%.1f", found, ms)
    known = _TRIED[key]
    if isinstance(known, str):
        raise NotExpressible(Containers.program_fails, f"{program}: {known}")
    return known


def _python_of(program: Path) -> Path:
    """The Python a command of an environment starts (``Scripts\\name.exe``), else ``program``.

    ``clio-kit``'s own is left as it is: it starts ``uv``, which does not work in a container.
    CLIO starts its servers from their environments once it knows them."""
    beside = program.with_name("python.exe" if os.name == "nt" else "python")
    if not beside.is_file() or not (program.parent.parent / "pyvenv.cfg").is_file():
        return program
    # Its script is packed behind the starter. ``uv`` is a program of its own, not Python's.
    script = program.stem.lower() != "clio-kit" and zipfile.is_zipfile(program)
    return beside if script else program


def started_by_python(command: str, args: Sequence[str]) -> tuple[str, list[str]]:
    """The command line that runs a command of an environment (``Scripts\\name.exe``) there.

    Such a command looks its own path up in full, which Windows refuses in a container. It is a
    script with a starter before it, and the environment's Python runs it as it is."""
    program = Path(shutil.which(command) or command)
    python = _python_of(program)
    if python == program or program.suffix.lower() != ".exe" or program.stem.lower() == "pythonw":
        return command, list(args)
    return str(python), [str(program), *args]


def _base_of(program: Path) -> Path:
    """The Python an environment was made from, where ``program`` is one's; else ``program``."""
    try:
        lines = (program.parent.parent / "pyvenv.cfg").read_text(encoding="utf-8").splitlines()
    except OSError:
        return program.resolve()
    home = next(
        (v.strip() for k, _, v in (x.partition("=") for x in lines) if k.strip() == "home"), ""
    )
    base = Path(home, program.name)
    return (base if home and base.is_file() else program).resolve()


def _try(
    program: Path, arguments: Sequence[str], capabilities: Sequence[str]
) -> dict[str, str] | str:
    """What ``program`` needs in a container, or why it does not work there."""
    argv = [str(program), *arguments]
    said = _fails(argv, capabilities, {})
    if program.stem.lower() != "node":
        return said or {}
    options = NODE_AS_GIVEN if said else ""
    if said and (said := _fails(argv, capabilities, {"NODE_OPTIONS": options})):
        return said
    child = [str(program), str(_SITE / "try_child.cjs")]
    if _fails_with_scratch(child, capabilities, {"NODE_OPTIONS": options}, timeout=8):
        piped = f"{options} {NODE_CHILD_PIPES}".strip()
        if said := _fails_with_scratch(child, capabilities, {"NODE_OPTIONS": piped}):
            # A child without pipes starts first: where that fails, nothing was learned of pipes.
            of_pipes = '"starts":"ok"' in said
            found = "without children's pipes" if of_pipes else "not tried for children's pipes"
            logger.warning("sandbox container node %s: %s", found, said)
            piped = f"{options} {NODE_NO_CHILDREN}".strip()
        options = piped
    return {"NODE_OPTIONS": options} if options else {}


def _fails_with_scratch(
    argv: Sequence[str],
    capabilities: Sequence[str],
    more: Mapping[str, str],
    *,
    timeout: float = _CHECK_S,
) -> str:
    """:func:`_fails` with what each program has: a temporary folder that the container writes, and
    a working folder that it reads. Node names that one when it starts a child, and Windows refuses
    the start (``ERROR_DIRECTORY``, which Node calls ``ENOENT``) where it cannot be opened."""
    from clio_agent import paths  # noqa: PLC0415 - import cycle
    from clio_agent.runtime.sandbox_cli import _run_icacls  # noqa: PLC0415 - import cycle

    around = paths.user_cache_dir()
    around.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="clio-try-", dir=around, ignore_cleanup_errors=True
    ) as name:
        sid = capability(Path(name), write=True)
        _entry(Path(name), sid, True, _run_icacls)
        temporary = {"TEMP": name, "TMP": name}
        return _fails(argv, (*capabilities, sid), {**more, **temporary}, timeout=timeout, cwd=name)


def works(program: str) -> str:
    """How ``program`` does in a container here, in one line: what CLIO sets for it, or why not."""
    from clio_agent.runtime.read_rules import command_read_roots  # noqa: PLC0415 - import cycle

    here = Path(launch.__file__).resolve().parents[1]
    places = (here, Path(sys.prefix), Path(sys.base_prefix))
    roots = (*command_read_roots(program, path_folders=False), *places)
    try:
        wanted = plan(FenceReadSpec(False, roots=tuple(map(str, roots))), ())
        give(wanted)
        more = settings_for((program,), wanted.capabilities)
    except NotExpressible as exc:
        return f"{exc.reason}: {exc}"
    return f"works {' '.join(f'{key}={value}' for key, value in more.items())}".strip()


def _fails(
    argv: Sequence[str],
    capabilities: Sequence[str],
    more: Mapping[str, str],
    *,
    timeout: float = _CHECK_S,
    cwd: str | None = None,
) -> str:
    """Why ``argv`` does not work in a container; ``""`` when it does. The program may be a
    plugin's own, so it sees what a command of the agent does of CLIO's variables."""
    from clio_agent.runtime.command_environment import command_environ  # noqa: PLC0415

    program, args = command(capabilities, argv)
    try:
        done = subprocess.run(  # noqa: S603 - a program the person declared, with fixed arguments
            [program, *args],
            input="",
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
            env={**command_environ(()), **more},
            cwd=cwd,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    return "" if done.returncode == 0 else f"exit {done.returncode}: {done.stderr.strip()[-2000:]}"


def command(
    capabilities: Sequence[str],
    argv: Sequence[str],
    *,
    ports: Sequence[int] = (),
    bare: bool = False,
) -> tuple[str, list[str]]:
    """The ``(command, args)`` that runs ``argv`` in a container with ``capabilities``.

    ``ports`` are those of CLIO's it reaches on this computer, its channel of the proxy among them;
    without that one it stays offline. ``bare`` starts it without the helper inside.
    """
    config: dict[str, Any] = {
        "capabilities": list(capabilities),
        "ports": [port for port in ports if port],
    }
    if bare:
        config["bare"] = True
    script = str(Path(launch.__file__).resolve())
    return sys.executable, ["-I", "-S", "-B", script, json.dumps(config), "--", *argv]


def check() -> dict[str, Any]:
    """Start a program of Windows' own in a container, which also tries the null device."""
    _remove_left()
    line = f"(type nul > nul) 2>&1 || exit {_NO_NULL_DEVICE}"
    program, args = command((), ["cmd.exe", "/d", "/c", line], bare=True)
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
        if done.returncode in (0, _NO_NULL_DEVICE):
            opens = "closed" if done.returncode else "open"
            return {"state": str(Containers.usable), "null_device": opens, "detail": ""}
        said = f"exit {done.returncode}: {(done.stderr + done.stdout).strip()[-300:]}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        said = str(exc)
    logger.warning("plugins run without containers reason=%s: %s", Containers.not_started, said)
    return {"state": str(Containers.not_started), "detail": said}


def usable(details: Mapping[str, Any]) -> bool:
    """Whether a fence with these ``details`` puts plugin processes in containers."""
    found = details.get(KEY)
    return isinstance(found, dict) and found.get("state") == Containers.usable


def unfit_note(text: str) -> str:
    """What to tell beside ``text``, a failed program's own words, when it is about ``NUL``."""
    if _PIPES_REFUSED in text:
        return PIPES_NOTE
    return NULL_DEVICE_NOTE if _NULL_REFUSED.search(text) else ""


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
    "KEY",
    "Containers",
    "NotExpressible",
    "Plan",
    "capability",
    "check",
    "command",
    "give",
    "kit_folders",
    "known_as",
    "known_outside",
    "left",
    "plan",
    "restored",
    "settings_for",
    "stays",
    "unfit_note",
    "works",
    "usable",
]
