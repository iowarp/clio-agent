"""What CLIO installs for one plugin alone, and how it gets there.

A plugin's Python packages (:mod:`clio_agent.plugins.environments`) and its npm packages
(:mod:`clio_agent.plugins.npm_packages`) are each installed once for a list the person accepted:
in the background when that happens, by whoever needs them first otherwise. This has what the two
share. On disk, under CLIO's data folder::

    <kind>/<plugin>/<lock>/     one installation, with environment.json: what it is, for whom
    <kind>/<plugin>/.staging-*  one being made
    <kind>/.locks/              who installs

``<kind>`` is ``pe`` for Python and ``pn`` for npm, each installed without waiting for the other.
``<plugin>`` and ``<lock>`` are short digests (Windows limits a path's length). An installation is
made in a staging folder and renamed when it is complete, so one that exists is whole.

It is made in the background worker of the managed runtimes
(:mod:`clio_agent.runtime.managed_runtimes`): it outlives the server that started it, another
server joins it, and what waits for it reports how far it is.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, ClassVar, Protocol

from filelock import Timeout

from clio_agent import paths
from clio_agent.platform_paths import atomic_write_text, remove_tree, rename_extended
from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError
from clio_agent.runtime import managed_runtimes, prepare_worker, trace
from clio_agent.runtime.install_lock import tool_install_lock
from clio_agent.runtime.install_staging import (
    Staging,
    installer_staging,
    remove_unfinished,
    unfinished,
)

__all__ = ["RECEIPT", "Installations", "PackageLock", "program", "read_receipt"]

#: The start of the name an installation has among the managed runtimes.
_NAME = "plugin-packages-"
RECEIPT = "environment.json"
_REQUEST = "request.json"
#: Seconds one is kept for its plugin's version to appear in the plugin store.
_GRACE_S = 600.0


class PackageLock(Protocol):
    """An accepted list of packages."""

    @property
    def text(self) -> str:
        """It as its file has it."""

    @property
    def digest(self) -> str:
        """What names it."""

    @property
    def requirements(self) -> tuple[str, ...]:
        """What the plugin states, that it was made from."""


class Installed(Protocol):
    """One that is there."""

    @property
    def root(self) -> Path:
        """Its folder."""


class Installations[L: PackageLock, F: Installed](ABC):
    """The installations of one kind, for the plugins of this home."""

    #: What the worker knows the kind by, and what a person reads.
    kind: ClassVar[str]
    #: Their folder in CLIO's data folder.
    folder: ClassVar[str]
    what: ClassVar[str]
    #: The reasons for "still being installed" and for a failure nothing else names.
    preparing: ClassVar[PackageProblem]
    failed: ClassVar[PackageProblem]

    def __init__(self, root: Path | None = None) -> None:
        """Use what is under ``root``; CLIO's data folder when it is left out."""

        self.root = root or paths.user_data_dir() / self.folder

    # What each kind says

    @staticmethod
    @abstractmethod
    def read(text: str) -> L:
        """A lock from its text."""

    @abstractmethod
    def find(self, plugin_id: str, lock: L) -> F | None:
        """The installation of exactly ``lock``, when it is there and can be used."""

    @abstractmethod
    def _made_of(self, lock: L) -> str:
        """The name of the folder for ``lock``."""

    @abstractmethod
    def _made(self, home: Path) -> F:
        """The installation in the folder ``home``."""

    @abstractmethod
    def _build(self, home: Path, lock: L, staging: Staging, report: Callable[[str], None]) -> None:
        """Install ``lock`` as the folder ``home``, which is not there yet."""

    def _usable(self, lock: L) -> None:  # noqa: B027 - most can be used
        """Refuse a lock this CLIO cannot use."""

    def _repaired(self, home: Path, staging: Staging) -> bool:
        """Whether one that cannot be used as it is could be put right."""

        return False

    def _first(self) -> None:  # noqa: B027 - one kind has something
        """Make what every installation of the kind uses."""

    def superseded(self) -> list[Path]:
        """What of that no installation uses any more."""

        return []

    # Installing and removing

    def start(self, plugin_id: str, version_digest: str, lock: L) -> None:
        """Install ``lock`` for a plugin in the background, and return at once.

        For the moment a plugin is accepted, or loaded by an agent. A failure is kept for
        what waits for the packages; :meth:`prepare` then tries again.
        """

        if os.environ.get(managed_runtimes.SKIP_ENV, "").strip() == "1":
            return
        if self._reused(plugin_id, version_digest, lock) is None:
            program(self._request(plugin_id, version_digest, lock)).prepare()

    def prepare(self, plugin_id: str, version_digest: str, lock: L) -> F:
        """The installation of exactly ``lock``, made first when it is not there.

        It waits for an installation that runs, whichever server started it, and shows how far
        it is on the running tool's row. A call that is stopped leaves the installation going.

        Args:
            plugin_id: The plugin, with its marketplace.
            version_digest: The accepted version that uses it (:meth:`collect`).
            lock: The packages accepted with that version.

        Raises:
            PluginPackagesError: They cannot be installed, or are not yet.
        """

        self._usable(lock)
        found = self._reused(plugin_id, version_digest, lock)
        if found is None:
            answer = managed_runtimes.wait(self._request(plugin_id, version_digest, lock))
            if answer is not None:
                raise PluginPackagesError(PackageProblem(answer["reason"]), answer["detail"])
            found = self._reused(plugin_id, version_digest, lock)
        if found is None:  # removed since: its plugin was
            raise PluginPackagesError(
                self.failed,
                f"The {self.what} of {plugin_id} were removed while they were prepared.",
            )
        return found

    def under_way(self, plugin_id: str, version_digest: str, lock: L) -> dict[str, Any] | None:
        """How far the installation of ``lock`` is, for who asks again rather than waits.

        It is started when none runs. ``None``: it is there. Otherwise a typed answer, as
        :func:`~clio_agent.runtime.managed_runtimes.wait` gives it. A failure is told once; who
        asks after that starts it again.

        Raises:
            PluginPackagesError: This CLIO cannot use the lock.
        """

        self._usable(lock)
        if self._reused(plugin_id, version_digest, lock) is not None:
            return None
        return program(self._request(plugin_id, version_digest, lock)).told()

    def install(
        self,
        plugin_id: str,
        version_digest: str,
        lock: L,
        report: Callable[[str], None] = lambda text: None,
    ) -> F:
        """Install ``lock`` for a plugin, in this process.

        :meth:`prepare` has the background worker do it. Threads and processes that install
        for one plugin take turns, and the later ones find it installed.

        Args:
            plugin_id: The plugin, with its marketplace.
            version_digest: The accepted version that uses it.
            lock: The packages accepted with that version.
            report: Is told how far it is.

        Raises:
            PluginPackagesError: They cannot be installed. Nothing of them is left.
        """

        self._usable(lock)
        self._first()
        folder = self._folder(plugin_id)
        with self._locked(folder.name):
            remove_unfinished(folder)
            home = self._home(plugin_id, lock)
            found = self._reused(plugin_id, version_digest, lock)
            if found is not None:
                return found
            with installer_staging(folder) as staging:
                if home.is_dir() and self._repaired(home, staging):
                    return self._reused(plugin_id, version_digest, lock) or self._made(home)
                remove_tree(home)
                made = staging.folder / "e"
                self._build(made, lock, staging, report)
                _write_receipt(made, plugin_id, lock, [version_digest])
                rename_extended(made, home)
            trace.event("PLUGIN-ENV", "installed plugin=%s path=%s", plugin_id, home)
        return self._made(home)

    def remove(self, plugin_id: str) -> None:
        """Remove every installation of a plugin, and end an installation that runs for it.

        For a plugin that was removed: end its processes first.
        """

        folder = self._folder(plugin_id)
        for work in self._works(folder.name):
            _end_worker(work)
        with self._locked(folder.name):
            remove_tree(folder)
        for work in self._works(folder.name):
            remove_tree(work)
            with _PROGRAMS_LOCK:
                _PROGRAMS.pop(work.name, None)

    def remove_abandoned(self) -> None:
        """Remove what installations killed midway left; one that runs is left alone."""

        for folder in self._plugins():
            if unfinished(folder):
                with contextlib.suppress(Timeout), self._locked(folder.name, timeout=0):
                    remove_unfinished(folder)

    def collect(self, used: Collection[str], *, dry_run: bool = False) -> list[dict[str, Any]]:
        """Remove what no accepted version uses, and what stopped installations left.

        :mod:`clio_agent.plugins.environment_gc` calls it, when no CLIO server runs: a
        running process may use what is removed here.

        Args:
            used: The digests of the versions of plugins that are kept.
            dry_run: Say what would go, and remove nothing.

        Returns:
            A row for each folder removed: ``path``, ``reason`` and ``bytes``.
        """

        rows: list[dict[str, Any]] = []

        def drop(path: Path, reason: str) -> None:
            rows.append({"path": str(path), "reason": reason, "bytes": _bytes(path)})
            if not dry_run:
                remove_tree(path)
            trace.event("PLUGIN-ENV", "%s dry_run=%s path=%s", reason, dry_run, path)

        for folder in self.superseded():
            drop(folder, "plugin_clio_superseded")
        for folder in self._plugins():
            try:
                with self._locked(folder.name, timeout=0):
                    for home in sorted(path for path in folder.iterdir() if path.is_dir()):
                        if reason := _unused(home, used):
                            drop(home, reason)
                    if not dry_run and not any(path.is_dir() for path in folder.iterdir()):
                        remove_tree(folder)
            except Timeout:
                trace.event("PLUGIN-ENV", "kept path=%s reason=installation_running", folder)
        return rows

    # How it is laid out

    def _plugins(self) -> list[Path]:
        """The folders of the plugins that have some."""

        found = self.root.iterdir() if self.root.is_dir() else ()
        return sorted(p for p in found if p.is_dir() and not p.name.startswith((".", "clio-")))

    def of_plugin(self, plugin_id: str) -> Path:
        """The folder of a plugin's installations, whether it exists or not."""

        return self._folder(plugin_id)

    def _folder(self, plugin_id: str) -> Path:
        return self.root / hashlib.sha256(plugin_id.encode("utf-8")).hexdigest()[:10]

    def _home(self, plugin_id: str, lock: L) -> Path:
        """Where the installation of ``lock`` is, whether it exists or not."""

        return self._folder(plugin_id) / self._made_of(lock)

    @contextmanager
    def _locked(self, name: str, *, timeout: float = -1) -> Iterator[None]:
        # Each call opens the lock file itself, which keeps this process's threads apart too:
        # one lock for them all would make the plugins wait for each other.
        lock = threading.Lock()
        with tool_install_lock(
            self.root / ".locks", thread_lock=lock, name=f"{name}.lock", timeout=timeout
        ):
            yield

    def _reused(self, plugin_id: str, version_digest: str, lock: L) -> F | None:
        """The installation that is there, which ``version_digest`` now uses too."""

        found = self.find(plugin_id, lock)
        if found is None or version_digest in read_receipt(found.root / RECEIPT).get(
            "versions", ()
        ):
            return found
        with self._locked(f"{found.root.parent.name}-versions"):
            versions = [*read_receipt(found.root / RECEIPT).get("versions", ()), version_digest]
            _write_receipt(found.root, plugin_id, lock, versions)
        return found

    def _request(self, plugin_id: str, version_digest: str, lock: L) -> str:
        """Write down what the worker is to install; returns the name it does so under."""

        home = self._home(plugin_id, lock)
        name = f"{_NAME}{self.kind}-{home.parent.name}-{home.name}"
        request = {
            "kind": self.kind,
            "root": str(self.root),
            "plugin": plugin_id,
            "version": version_digest,
            "lock": lock.text,
        }
        atomic_write_text(prepare_worker.folder(name) / _REQUEST, json.dumps(request))
        return name

    def _works(self, plugin: str) -> list[Path]:
        """Where the installations for a plugin keep their requests and records."""

        parent = prepare_worker.folder(_NAME).parent
        return sorted(parent.glob(f"{_NAME}{self.kind}-{plugin}-*"))


def _of(kind: str, root: Path) -> Installations[Any, Any]:
    if kind == "npm":
        from clio_agent.plugins.npm_packages import NpmPackages  # noqa: PLC0415 - uses this

        return NpmPackages(root)
    from clio_agent.plugins.environments import PluginEnvironments  # noqa: PLC0415 - uses this

    return PluginEnvironments(root)


class _Packages(managed_runtimes.Program):
    """The installation of one plugin's packages, as one of the programs a worker prepares."""

    def __init__(self, name: str, request: Mapping[str, str]) -> None:
        kept = self._kept = _of(request["kind"], Path(request["root"]))
        plugin, version, lock = request["plugin"], request["version"], kept.read(request["lock"])
        super().__init__(
            name,
            f"the {kept.what} of {plugin}",
            lambda: kept.find(plugin, lock) is not None,
            lambda report: kept.install(plugin, version, lock, report),
        )

        self._asked: managed_runtimes.Outcome | None = None

    def told(self) -> dict[str, Any] | None:
        """:meth:`Installations.under_way`, of this one."""

        with _PROGRAMS_LOCK:
            task = self._asked = self._asked or self.prepare()
            if not task.done():
                return self.preparing()
            self._asked = None
        outcome = task.result()
        return None if outcome["status"] == "ready" else outcome

    def _failed(self, exc: BaseException) -> dict[str, Any]:
        if not isinstance(exc, PluginPackagesError):
            exc = PluginPackagesError(self._kept.failed, f"For {self.label}: {exc}.")
        return _answer("failed", exc)

    def _outcome(self) -> dict[str, Any]:
        outcome = super()._outcome()
        if outcome["status"] == "ready":
            return outcome
        said = str(outcome["message"])
        said = said[:1].upper() + said[1:]
        try:
            reason = PackageProblem(outcome["reason"])
        except ValueError:  # the worker ended and gave no reason; the message names its log
            reason = self._kept.failed
        return _answer("failed", PluginPackagesError.from_message(reason, said))

    def preparing(self) -> dict[str, Any]:
        """The typed answer while they are installed."""

        progress = super().preparing()["progress_text"]
        problem = PluginPackagesError(
            self._kept.preparing,
            f"CLIO is still getting {self.label}. {progress}.",
        )
        return {**_answer("preparing", problem), "progress_text": progress}


def _answer(status: str, problem: PluginPackagesError) -> dict[str, Any]:
    return {
        "status": status,
        "reason": problem.reason.value,
        "message": problem.message,
        "detail": problem.detail,
        "fix": problem.fix,
    }


_PROGRAMS: dict[str, _Packages] = {}
_PROGRAMS_LOCK = threading.Lock()


def program(name: str) -> _Packages:
    """The installation called ``name``, for the managed runtimes and their worker.

    Raises:
        KeyError: No installation was asked for under that name.
    """

    with _PROGRAMS_LOCK:
        if name not in _PROGRAMS:
            request = read_receipt(prepare_worker.folder(name) / _REQUEST)
            if not name.startswith(_NAME) or not request:
                raise KeyError(name)
            _PROGRAMS[name] = _Packages(name, request)
        return _PROGRAMS[name]


def _end_worker(work: Path) -> None:
    """End the process that installs for ``work``, with ``uv``; its partial files go."""

    import psutil  # noqa: PLC0415

    from clio_agent.runtime import package_preparation  # noqa: PLC0415

    record = package_preparation.current(work) or {}
    pid = int(record.get("pid") or 0)
    if record.get("state") != "preparing" or pid in (0, os.getpid()):
        return
    with contextlib.suppress(psutil.Error):
        worker = psutil.Process(pid)  # `current` compared when it was started
        started = worker.children(recursive=True)
        worker.terminate()
        _, left = psutil.wait_procs([worker, *started], timeout=10)
        for process in left:
            process.kill()


def read_receipt(path: Path) -> dict[str, Any]:
    """A JSON object from a file; empty when there is none to read."""

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_receipt(home: Path, plugin_id: str, lock: PackageLock, versions: Sequence[str]) -> None:
    receipt = {
        "plugin": plugin_id,
        "versions": list(versions),
        "lock": lock.digest,
        "requirements": list(lock.requirements),
        "python": sys.version.split()[0],
        "used_at": time.time(),
    }
    atomic_write_text(home / RECEIPT, json.dumps(receipt, indent=2))


def _unused(home: Path, used: Collection[str]) -> str:
    """Why nothing needs the folder ``home`` of a plugin; empty when something does."""

    if home.name.startswith("."):
        return "plugin_environment_unfinished"
    receipt = read_receipt(home / RECEIPT)
    if time.time() - float(receipt.get("used_at") or 0) < _GRACE_S:
        return ""
    if set(used) & set(receipt.get("versions", ())):
        return ""
    return "plugin_environment_unused"


def _bytes(folder: Path) -> int:
    return sum(file.lstat().st_size for file in folder.rglob("*") if not file.is_dir())
