"""A plugin's Python packages, in an environment of that plugin alone.

A plugin states the packages its code needs in ``requirements``. They are never installed
into CLIO. :meth:`PluginEnvironments.lock` finds the exact packages
(:mod:`clio_agent.plugins.environment_lock`), the person accepts the plugin with them, and
:meth:`PluginEnvironments.prepare` installs exactly those, wheels only and with their hashes.

Every plugin whose code runs outside the server has an environment, one without requirements
too: it then holds pydantic alone and needs no package index. With it comes a folder holding
``clio`` and nothing else, for what the plugin's file imports
(:mod:`clio_agent.plugins.environment_authoring`).

On disk, under CLIO's data folder::

    pe/<plugin>/<lock>/     one environment: a virtual environment, and environment.json
    pe/<plugin>/.staging-*  one being installed
    pe/clio-<digest>/       the ``clio`` package of one version of CLIO
    pe/.locks/              who installs

``<plugin>`` and ``<lock>`` are short digests (Windows limits a path's length). An environment
is built in a staging folder and renamed when it is complete and its Python has imported what
every plugin needs, so one that exists is whole. The downloads are kept in the staging folder
too and their files moved from there: two plugins never share a file, and nothing is written
to a cache an agent's shell can write.

The installation runs in the background worker of the managed runtimes
(:mod:`clio_agent.runtime.managed_runtimes`): it outlives the server that started it, another
server joins it, and what waits for it reports how far it is.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from filelock import Timeout

from clio_agent import paths
from clio_agent.platform_paths import atomic_write_text, remove_tree, rename_extended
from clio_agent.plugins.environment_authoring import (
    authoring_digest,
    copy_clio,
    copy_pydantic,
    pydantic_versions,
)
from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError
from clio_agent.plugins.environment_lock import (
    LOCK_FILE,
    Lock,
    LockPlatform,
    authoring_requirements,
    problem_of,
    required_uv,
    resolve,
    running_python,
)
from clio_agent.runtime import managed_runtimes, own_downloads, prepare_worker, trace
from clio_agent.runtime.install_lock import tool_install_lock
from clio_agent.runtime.install_staging import (
    Staging,
    installer_staging,
    remove_unfinished,
    unfinished,
)
from clio_agent.runtime.tool_isolation import uv_process_env
from clio_agent.runtime.uv_environments import (
    built_for_this_interpreter,
    environment_python,
    no_window,
    pinned_install_command,
    venv_command,
)

__all__ = ["Environment", "PluginEnvironments", "program"]

#: The start of the name an installation has among the managed runtimes.
_NAME = "plugin-packages-"
_RECEIPT = "environment.json"
_REQUEST = "request.json"
#: Seconds an environment is kept for its plugin's version to appear in the plugin store.
_GRACE_S = 600.0

#: Runs a file with ``clio`` and the environment's packages to import, and nothing of CLIO.
_BOOT = (
    "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); sys.argv.pop(0); "
    "runpy.run_path(sys.argv[0], run_name='__main__')"
)

_PROGRAMS_LOCK = threading.Lock()


@dataclass(frozen=True)
class Environment:
    """A plugin's installed packages, ready to run its code with.

    Attributes:
        root: The virtual environment's folder. A fence lets the plugin's process read it.
        python: Its interpreter.
        authoring: The folder that holds ``clio`` and nothing else, to put on ``sys.path``.
            The process must be able to read it too.
    """

    root: Path
    python: Path
    authoring: Path

    def command(self, script: Path, *arguments: str) -> list[str]:
        """The command that runs the file ``script`` as ``__main__`` with ``arguments``.

        It imports the standard library, the plugin's packages and ``clio``. ``PYTHONPATH``,
        the current folder and the person's own packages are left out (``-I``), and nothing is
        written beside what it imports (``-B``).
        """

        head = [str(self.python), "-I", "-B", "-c", _BOOT]
        return [*head, str(self.authoring), str(script), *arguments]


class PluginEnvironments:
    """The environments of the plugins of this home."""

    def __init__(self, root: Path | None = None) -> None:
        """Use the environments under ``root``; CLIO's data folder when it is left out."""

        self.root = root or paths.user_data_dir() / "pe"

    def lock(
        self,
        requirements: Sequence[str],
        python: str | None = None,
        platforms: Collection[LockPlatform] | None = None,
    ) -> Lock:
        """The exact packages for ``requirements``: see :func:`.environment_lock.resolve`."""

        return resolve(requirements, python, platforms)

    def size(self, lock: Lock) -> int | None:
        """How many bytes this computer downloads for ``lock``; nothing is downloaded to know.

        ``None`` when the package index does not state the sizes (PyPI does).

        Raises:
            PluginPackagesError: A package has no wheel for this computer.
        """

        sizes = [package.size for package in lock.packages()]
        return None if None in sizes else sum(size or 0 for size in sizes)

    def find(self, plugin_id: str, lock: Lock) -> Environment | None:
        """The environment for exactly ``lock``, when it is installed and can be used."""

        home = self._home(plugin_id, lock)
        clio = self._clio()
        if (
            not (home / _RECEIPT).is_file()
            or not (clio / "clio" / "__init__.py").is_file()
            or not environment_python(home).exists()
            or not built_for_this_interpreter(home)
        ):
            return None
        return self._made(home)

    def start(self, plugin_id: str, version_digest: str, lock: Lock) -> None:
        """Install ``lock`` for a plugin in the background, and return at once.

        For the moment a plugin is accepted, or loaded by an agent. A failure is kept for
        what waits for the packages; :meth:`prepare` then tries again.
        """

        if os.environ.get(managed_runtimes.SKIP_ENV, "").strip() == "1":
            return
        if self._reused(plugin_id, version_digest, lock) is None:
            program(self._request(plugin_id, version_digest, lock)).prepare()

    def prepare(self, plugin_id: str, version_digest: str, lock: Lock) -> Environment:
        """The environment for exactly ``lock``, installed first when it is not there.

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
                PackageProblem.packages_install_failed,
                f"The Python packages of {plugin_id} were removed while they were prepared.",
            )
        return found

    def install(
        self,
        plugin_id: str,
        version_digest: str,
        lock: Lock,
        report: Callable[[str], None] = lambda text: None,
    ) -> Environment:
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
        self._install_clio()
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
        """Remove every environment of a plugin, and end an installation that runs for it.

        For a plugin that was removed: end its processes first.
        """

        folder = self._folder(plugin_id)
        for work in _prepare_folders(folder.name):
            _end_worker(work)
        with self._locked(folder.name):
            remove_tree(folder)
        for work in _prepare_folders(folder.name):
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

        for folder in sorted(self.root.glob("clio-*")):
            if folder != self._clio():
                drop(folder, "plugin_clio_superseded")
        for folder in self._plugins():
            try:
                with self._locked(folder.name, timeout=0):
                    for home in sorted(folder.iterdir()):
                        if reason := _unused(home, used):
                            drop(home, reason)
                    if not dry_run and not any(folder.iterdir()):
                        folder.rmdir()
            except Timeout:
                trace.event("PLUGIN-ENV", "kept path=%s reason=installation_running", folder)
        return rows

    # How it is laid out

    def _plugins(self) -> list[Path]:
        """The folders of the plugins that have environments."""

        found = self.root.iterdir() if self.root.is_dir() else ()
        return sorted(p for p in found if p.is_dir() and not p.name.startswith((".", "clio-")))

    def _folder(self, plugin_id: str) -> Path:
        return self.root / hashlib.sha256(plugin_id.encode("utf-8")).hexdigest()[:10]

    def _home(self, plugin_id: str, lock: Lock) -> Path:
        """Where the environment for ``lock`` is, whether it exists or not."""

        made_of = lock.digest
        if not lock.requirements:  # it has CLIO's own pydantic, which an update changes
            made_of = hashlib.sha256(
                f"{made_of}{json.dumps(pydantic_versions())}".encode()
            ).hexdigest()
        return self._folder(plugin_id) / made_of[:12]

    def _clio(self) -> Path:
        return self.root / f"clio-{authoring_digest()[:12]}"

    def _made(self, home: Path) -> Environment:
        return Environment(home, environment_python(home), self._clio())

    @contextmanager
    def _locked(self, name: str, *, timeout: float = -1) -> Iterator[None]:
        # Each call opens the lock file itself, which keeps this process's threads apart too:
        # one lock for them all would make the plugins wait for each other.
        lock = threading.Lock()
        with tool_install_lock(
            self.root / ".locks", thread_lock=lock, name=f"{name}.lock", timeout=timeout
        ):
            yield

    def _usable(self, lock: Lock) -> None:
        """Refuse a lock made for a Python or a pydantic this CLIO does not run plugins with."""

        if lock.python != running_python():
            raise PluginPackagesError(
                PackageProblem.package_lock_outdated,
                f"The plugin's packages were accepted for Python {lock.python}, and CLIO now "
                f"runs Python {running_python()}.",
            )
        if not lock.requirements:
            return
        has = {package.name: package.version for package in lock.packages()}
        for need in authoring_requirements():
            if has.get(need.name, "") not in need.specifier:
                raise PluginPackagesError(
                    PackageProblem.package_lock_outdated,
                    f"The plugin's packages were accepted for another version of CLIO: this one "
                    f"needs {need}, and they have {has.get(need.name) or 'none'}.",
                )

    def _reused(self, plugin_id: str, version_digest: str, lock: Lock) -> Environment | None:
        """The installed environment, which ``version_digest`` now uses too."""

        found = self.find(plugin_id, lock)
        if found is None or version_digest in _read(found.root / _RECEIPT).get("versions", ()):
            return found
        with self._locked(f"{found.root.parent.name}-versions"):
            versions = [*_read(found.root / _RECEIPT).get("versions", ()), version_digest]
            _write_receipt(found.root, plugin_id, lock, versions)
        return found

    def _request(self, plugin_id: str, version_digest: str, lock: Lock) -> str:
        """Write down what the worker is to install; returns the name it does so under."""

        home = self._home(plugin_id, lock)
        name = f"{_NAME}{home.parent.name}-{home.name}"
        request = {
            "root": str(self.root),
            "plugin": plugin_id,
            "version": version_digest,
            "lock": lock.text,
        }
        atomic_write_text(prepare_worker.folder(name) / _REQUEST, json.dumps(request))
        return name

    # Installing

    def _install_clio(self) -> None:
        if (self._clio() / "clio" / "__init__.py").is_file():
            return
        with self._locked("clio"):
            remove_unfinished(self.root / ".clio")
            if not self._clio().is_dir():
                with installer_staging(self.root / ".clio") as staging:
                    made = staging.folder / "c"
                    copy_clio(made)
                    rename_extended(made, self._clio())

    def _build(
        self, home: Path, lock: Lock, staging: Staging, report: Callable[[str], None]
    ) -> None:
        uv, packages = required_uv(), lock.packages()
        size = self.size(lock)
        about = f"{len(packages)} Python package{'' if len(packages) == 1 else 's'}"
        if size:
            about += f", {max(1, round(size / 1_000_000))} MB"
        self._uv(venv_command(uv, home, "--relocatable"), staging, lambda line: None)
        if packages:
            pinned = staging.folder / LOCK_FILE
            pinned.write_text(lock.text, encoding="utf-8", newline="\n")
            flags = ("--preview-features", "pylock", "--compile-bytecode")
            report(f"Installing {about}")
            self._uv(
                pinned_install_command(uv, home, pinned, *flags),
                staging,
                lambda line: report(f"Installing {about}: {line}"),
            )
        else:
            copy_pydantic(_site_packages(home))
        self._probe(home, staging)

    def _repaired(self, home: Path, staging: Staging) -> bool:
        """Give an installed environment this Python: the one it was made with has moved.

        An app moved to another folder, or an updated one, keeps the packages it has.
        """

        try:
            self._uv(
                venv_command(required_uv(), home, "--relocatable", "--allow-existing"),
                staging,
                lambda line: None,
            )
            self._probe(home, staging)
        except PluginPackagesError as problem:
            trace.event("PLUGIN-ENV", "made again path=%s reason=%s", home, problem.reason)
            return False
        return built_for_this_interpreter(home)

    def _probe(self, home: Path, staging: Staging) -> None:
        """Have the environment's Python import what every plugin needs."""

        probe = staging.folder / "probe.py"
        probe.write_text("import clio.plugin, pydantic\n", encoding="utf-8")
        ran = subprocess.run(  # noqa: S603 - the interpreter just made and a file of ours
            self._made(home).command(probe),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=staging.folder,
            check=False,
            **no_window(),
        )
        if ran.returncode:
            raise PluginPackagesError(
                PackageProblem.packages_install_failed,
                f"The installed packages do not work on this computer: {ran.stderr[-2000:]}",
            )

    def _uv(self, command: list[str], staging: Staging, said: Callable[[str], None]) -> None:
        """Run ``uv``, passing on what it downloads.

        Raises:
            PluginPackagesError: It failed, or could not be started.
        """

        from clio_agent.runtime.document_stack.process import kill_tree  # noqa: PLC0415

        env = {
            **uv_process_env(),
            **staging.env(),
            "UV_CACHE_DIR": str(staging.folder / "cache"),
        }
        try:
            process = own_downloads.start(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=staging.folder,
                env=env,
                **no_window(),
            )
        except OSError as exc:
            raise PluginPackagesError(
                PackageProblem.packages_install_failed, f"`uv` could not be started: {exc}."
            ) from exc
        lines: list[str] = []
        try:
            staging.started(process.pid)
            assert process.stderr is not None
            for line in process.stderr:
                lines.append(line)
                if line.strip().startswith("Downloading "):
                    said(line.strip().removeprefix("Downloading "))
            process.wait()
        except BaseException:
            kill_tree(process)
            raise
        if process.returncode:
            raise problem_of("".join(lines))


class _Packages(managed_runtimes.Program):
    """The installation of one plugin's packages, as one of the programs a worker prepares."""

    def __init__(self, name: str, request: Mapping[str, str]) -> None:
        environments = PluginEnvironments(Path(request["root"]))
        plugin, version, lock = request["plugin"], request["version"], Lock.parse(request["lock"])
        super().__init__(
            name,
            f"the Python packages of {plugin}",
            lambda: environments.find(plugin, lock) is not None,
            lambda report: environments.install(plugin, version, lock, report),
        )

    def _failed(self, exc: BaseException) -> dict[str, Any]:
        if not isinstance(exc, PluginPackagesError):
            exc = PluginPackagesError(
                PackageProblem.packages_install_failed, f"For {self.label}: {exc}."
            )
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
            reason = PackageProblem.packages_install_failed
        return _answer("failed", PluginPackagesError.from_message(reason, said))

    def preparing(self) -> dict[str, Any]:
        """The typed answer while they are installed."""

        progress = super().preparing()["progress_text"]
        problem = PluginPackagesError(
            PackageProblem.packages_preparing,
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


def program(name: str) -> managed_runtimes.Program:
    """The installation called ``name``, for the managed runtimes and their worker.

    Raises:
        KeyError: No installation was asked for under that name.
    """

    with _PROGRAMS_LOCK:
        if name not in _PROGRAMS:
            request = _read(prepare_worker.folder(name) / _REQUEST)
            if not name.startswith(_NAME) or not request:
                raise KeyError(name)
            _PROGRAMS[name] = _Packages(name, request)
        return _PROGRAMS[name]


def _prepare_folders(plugin: str) -> list[Path]:
    """Where the installations for a plugin keep their requests and records."""

    parent = prepare_worker.folder(_NAME).parent
    return sorted(parent.glob(f"{_NAME}{plugin}-*"))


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


def _site_packages(home: Path) -> Path:
    if os.name == "nt":
        return home / "Lib" / "site-packages"
    return home / "lib" / f"python{running_python()}" / "site-packages"


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_receipt(home: Path, plugin_id: str, lock: Lock, versions: Sequence[str]) -> None:
    receipt = {
        "plugin": plugin_id,
        "versions": list(versions),
        "lock": lock.digest,
        "requirements": list(lock.requirements),
        "python": sys.version.split()[0],
        "used_at": time.time(),
    }
    atomic_write_text(home / _RECEIPT, json.dumps(receipt, indent=2))


def _unused(home: Path, used: Collection[str]) -> str:
    """Why nothing needs the folder ``home`` of a plugin; empty when something does."""

    if home.name.startswith("."):
        return "plugin_environment_unfinished"
    receipt = _read(home / _RECEIPT)
    if time.time() - float(receipt.get("used_at") or 0) < _GRACE_S:
        return ""
    if set(used) & set(receipt.get("versions", ())):
        return ""
    return "plugin_environment_unused"


def _bytes(folder: Path) -> int:
    return sum(file.lstat().st_size for file in folder.rglob("*") if not file.is_dir())
