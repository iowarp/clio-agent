"""A plugin's Python packages, in an environment of that plugin alone.

A plugin states the packages its code needs in ``requirements``. They are never installed
into CLIO. :meth:`PluginEnvironments.lock` finds the exact packages
(:mod:`clio_agent.plugins.environment_lock`), the person accepts the plugin with them, and
:meth:`PluginEnvironments.prepare` installs exactly those, wheels only and with their hashes.

Every plugin whose code runs outside the server has an environment, one without requirements
too: it then holds pydantic alone and needs no package index. With it comes a folder holding
``clio`` and nothing else, for what the plugin's file imports
(:mod:`clio_agent.plugins.environment_authoring`).

An environment is a folder of the plugin's (:mod:`clio_agent.plugins.installations`, which
installs it in the background and removes it); ``pe/clio-<digest>/`` beside them is the ``clio``
package of one version of CLIO. Its Python has imported what every plugin needs before it counts
as there. A desktop bundle carries the packages of some plugins
(:mod:`clio_agent.plugins.bundled_packages`): those need no index. The downloads are kept in the
staging folder too and their files moved from there: two plugins never share a file, and nothing
is written to a cache an agent's shell can write.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from clio_agent.platform_paths import rename_extended
from clio_agent.plugins import bundled_packages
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
    problem_of,
    required_uv,
    resolve,
    running_python,
)
from clio_agent.plugins.installations import RECEIPT, Installations
from clio_agent.runtime import own_downloads, trace
from clio_agent.runtime.install_staging import Staging, installer_staging, remove_unfinished
from clio_agent.runtime.tool_isolation import uv_process_env
from clio_agent.runtime.uv_environments import (
    built_for_this_interpreter,
    environment_python,
    no_window,
    pinned_install_command,
    venv_command,
)

__all__ = ["Environment", "PluginEnvironments"]

#: Runs a file with ``clio`` and the environment's packages to import, and nothing of CLIO.
_BOOT = (
    "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); sys.argv.pop(0); "
    "runpy.run_path(sys.argv[0], run_name='__main__')"
)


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


class PluginEnvironments(Installations[Lock, Environment]):
    """The environments of the plugins of this home."""

    kind = "python"
    folder = "pe"
    what = "Python packages"
    preparing = PackageProblem.packages_preparing
    failed = PackageProblem.packages_install_failed

    @staticmethod
    def read(text: str) -> Lock:
        """A lock from its text."""

        return Lock.parse(text)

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
            not (home / RECEIPT).is_file()
            or not (clio / "clio" / "__init__.py").is_file()
            or not environment_python(home).exists()
            or not built_for_this_interpreter(home)
        ):
            return None
        return self._made(home)

    def superseded(self) -> list[Path]:
        """The ``clio`` packages of other versions of CLIO."""

        return [folder for folder in sorted(self.root.glob("clio-*")) if folder != self._clio()]

    def _made_of(self, lock: Lock) -> str:
        made_of = lock.digest
        if not lock.requirements:  # it has CLIO's own pydantic, which an update changes
            made_of = hashlib.sha256(
                f"{made_of}{json.dumps(pydantic_versions())}".encode()
            ).hexdigest()
        return made_of[:12]

    def _clio(self) -> Path:
        return self.root / f"clio-{authoring_digest()[:12]}"

    def _made(self, home: Path) -> Environment:
        return Environment(home, environment_python(home), self._clio())

    def _usable(self, lock: Lock) -> None:
        """Refuse a lock made for a Python or a pydantic this CLIO does not run plugins with."""

        if (why := lock.outdated()) is not None:
            raise PluginPackagesError(PackageProblem.package_lock_outdated, why)

    # Installing

    def _first(self) -> None:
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
        carried = (
            bundled_packages.pins(lock)
            if packages
            else bundled_packages.pydantic_pins(pydantic_versions())
        )
        if carried is not None:
            pinned, text = staging.folder / "requirements.txt", carried.requirements
            flags = ["--no-index", "--find-links", str(carried.folder)]
        elif packages:
            pinned, text = staging.folder / LOCK_FILE, lock.text
            flags = ["--preview-features", "pylock"]
        else:
            copy_pydantic(_site_packages(home))
            self._probe(home, staging)
            return
        pinned.write_text(text, encoding="utf-8", newline="\n")
        report(f"Installing {about}")
        self._uv(
            pinned_install_command(uv, home, pinned, *flags, "--compile-bytecode"),
            staging,
            lambda line: report(f"Installing {about}: {line}"),
        )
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


def _site_packages(home: Path) -> Path:
    if os.name == "nt":
        return home / "Lib" / "site-packages"
    return home / "lib" / f"python{running_python()}" / "site-packages"
