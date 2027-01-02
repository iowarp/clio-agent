"""The lock of npm packages in a plugin package: writing it at export, and checking that it is there.

An exported package says itself which npm packages it brings (``npm-lock.json``), so whoever
installs it gets those and no others, and loading it asks the registry nothing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.findings import Finding, FindingCode
from clio_agent.plugins.npm_lock import NPM_LOCK_FILE, NpmLock
from clio_agent.plugins.packager import PackageFile, PackageFiles

__all__ = ["npm_lock_findings", "with_npm_lock"]


def with_npm_lock(files: PackageFiles, requirements: Sequence[str]) -> PackageFiles:
    """``files`` with the lock of ``requirements``: the one that is there while it is for exactly
    these, so that an export changes no version by itself, else what the registry has now.

    Raises:
        PluginPackagesError: They cannot be looked up.
    """

    from clio_agent.plugins.npm_locks import look_up  # noqa: PLC0415 - it needs the store

    if not requirements:
        return {path: file for path, file in files.items() if path != NPM_LOCK_FILE}
    if _for_these(files, requirements):
        return files
    lock = PackageFile(look_up(requirements).text.encode("utf-8"))
    return dict(sorted({**files, NPM_LOCK_FILE: lock}.items()))


def npm_lock_findings(
    files: Mapping[str, PackageFile], requirements: Sequence[str]
) -> tuple[Finding, ...]:
    """What is wrong with the lock of a package whose manifest has these ``npm_requirements``."""

    if not requirements:
        return ()
    try:
        if _for_these(files, requirements):
            return ()
        what = "is missing" if NPM_LOCK_FILE not in files else "is for other npm packages"
        said = f"{NPM_LOCK_FILE} {what}: the package does not say which it brings exactly."
    except PluginPackagesError as exc:
        said = exc.detail
    return (
        Finding(
            code=FindingCode.requirements_failed,
            message=said,
            file=NPM_LOCK_FILE,
            fix="Run `clio-agent plugin export` on this package. It looks the packages up and "
            "writes the file.",
        ),
    )


def _for_these(files: Mapping[str, PackageFile], requirements: Sequence[str]) -> bool:
    file = files.get(NPM_LOCK_FILE)
    return file is not None and NpmLock.parse(file.data.decode("utf-8")).covers(requirements)
