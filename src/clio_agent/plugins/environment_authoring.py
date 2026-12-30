"""The part of ``clio`` a plugin is written with, for a process that has none of CLIO.

``clio`` is installed beside ``clio_agent`` and everything CLIO depends on, so a plugin's
process cannot be given CLIO's own ``site-packages``. It gets a folder that holds a copy of
the ``clio`` package and nothing else (:func:`copy_clio`). What a plugin's file imports
from it needs the standard library and pydantic only; pydantic is in the plugin's environment,
from the plugin's lock, or copied from CLIO's own for a plugin with no requirements
(:func:`copy_pydantic`).
"""

from __future__ import annotations

import compileall
import functools
import hashlib
import importlib.metadata
import shutil
from pathlib import Path

from packaging.requirements import Requirement

from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError
from clio_agent.plugins.environment_lock import authoring_requirements

__all__ = ["authoring_digest", "copy_clio", "copy_pydantic", "pydantic_versions"]


def _source() -> Path:
    import clio  # noqa: PLC0415 - loads its __init__ only

    return Path(clio.__path__[0]).resolve()


@functools.cache
def authoring_digest() -> str:
    """The digest of the running CLIO's ``clio`` package, read once in a process."""

    source, digest = _source(), hashlib.sha256()
    for file in sorted(source.rglob("*")):
        if file.is_file() and "__pycache__" not in file.parts:
            digest.update(file.relative_to(source).as_posix().encode("utf-8") + b"\0")
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def copy_clio(folder: Path) -> None:
    """Copy the running CLIO's ``clio`` package into ``folder``, compiled."""

    shutil.copytree(_source(), folder / "clio", ignore=shutil.ignore_patterns("__pycache__"))
    compileall.compile_dir(str(folder), quiet=2)


def pydantic_versions() -> dict[str, str]:
    """pydantic and what it needs, as the running CLIO has them: names and versions."""

    found: dict[str, str] = {}
    wanted = [need.name for need in authoring_requirements()]
    while wanted:
        if (name := wanted.pop()) in found:
            continue
        package = importlib.metadata.distribution(name)
        found[name] = package.version
        needs = map(Requirement, package.requires or [])
        wanted += [n.name for n in needs if n.marker is None or n.marker.evaluate({"extra": ""})]
    return dict(sorted(found.items()))


def copy_pydantic(site_packages: Path) -> None:
    """Copy the running CLIO's pydantic, and what it needs, into ``site_packages``.

    Raises:
        PluginPackagesError: CLIO's own installation does not say which files they are.
    """

    for name in pydantic_versions():
        package = importlib.metadata.distribution(name)
        if not package.files:
            raise PluginPackagesError(
                PackageProblem.packages_install_failed,
                f"CLIO's own copy of {name} has no list of its files.",
            )
        for file in package.files:
            if ".." in file.parts or file.suffix == ".pyc":
                continue
            target = site_packages / file
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(file.locate()), target)
    compileall.compile_dir(str(site_packages), quiet=2)
