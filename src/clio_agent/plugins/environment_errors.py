"""Why a plugin's Python or npm packages cannot be used, as one typed error."""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum

from clio_agent.plugins.findings import Finding, FindingCode

__all__ = ["PackageProblem", "PluginPackagesError"]


class PackageProblem(StrEnum):
    """Why a plugin's packages could not be found or installed. The API carries the value."""

    #: A requirement is not a package's name with versions.
    requirement_invalid = "requirement_invalid"
    #: A requirement is an address or a path.
    requirement_not_from_index = "requirement_not_from_index"
    #: A package comes only as source, which is code that would run to install it.
    package_source_only = "package_source_only"
    #: No wheel of a package fits this computer.
    package_no_wheel = "package_no_wheel"
    #: No versions fit together, or a package does not exist.
    packages_not_found = "packages_not_found"
    #: The package index did not answer.
    packages_no_network = "packages_no_network"
    #: A download is not the file that was accepted.
    package_hash_mismatch = "package_hash_mismatch"
    #: The accepted list of packages cannot be read, or asks for what CLIO refuses.
    package_lock_invalid = "package_lock_invalid"
    #: The packages were accepted for another version of Python, or of CLIO.
    package_lock_outdated = "package_lock_outdated"
    #: CLIO's own ``uv`` is not there.
    packages_no_uv = "packages_no_uv"
    #: CLIO installs no packages on this kind of computer.
    packages_no_platform = "packages_no_platform"
    #: They are still being installed.
    packages_preparing = "packages_preparing"
    #: Anything else ``uv`` or the system reported.
    packages_install_failed = "packages_install_failed"

    #: The person's settings for npm name a registry CLIO cannot use.
    npm_registry_invalid = "npm_registry_invalid"
    #: A package or a version of it is not in the registry, or no versions fit together.
    npm_packages_not_found = "npm_packages_not_found"
    #: The npm registry did not answer, or refused.
    npm_no_network = "npm_no_network"
    #: A download from the npm registry is not the file that was accepted.
    npm_package_hash_mismatch = "npm_package_hash_mismatch"
    #: The plugin package brings no list of the npm packages it requires, or one for others.
    npm_lock_missing = "npm_lock_missing"
    #: The list of npm packages cannot be read, or asks for what CLIO refuses.
    npm_lock_invalid = "npm_lock_invalid"
    #: An npm package is not for this kind of computer.
    npm_package_no_platform = "npm_package_no_platform"
    #: The npm packages are still being installed.
    npm_packages_preparing = "npm_packages_preparing"
    #: Anything else that went wrong with them.
    npm_packages_install_failed = "npm_packages_install_failed"


_RETRY = "Try again. If it fails again, look at the message above for the cause."

_FIXES: Mapping[PackageProblem, str] = {
    PackageProblem.requirement_invalid: 'Write it as `["pymatgen>=2026.1"]`.',
    PackageProblem.requirement_not_from_index: (
        'Name the package and its versions, as in `"pymatgen>=2026.1"`. CLIO installs only '
        "packages of the package index."
    ),
    PackageProblem.package_source_only: (
        "Ask for a version that has a wheel for this Python, or for another package. CLIO "
        "installs no source packages, because installing one runs its code."
    ),
    PackageProblem.package_no_wheel: (
        "Ask for a version that has one, or use the plugin on another computer."
    ),
    PackageProblem.packages_not_found: "Correct the plugin's `requirements`.",
    PackageProblem.packages_no_network: (
        "Connect this computer to the internet once, or set its package index, and try again. "
        "CLIO keeps the packages, so later uses need no network."
    ),
    PackageProblem.package_hash_mismatch: (
        "Select Update packages to accept the present files, if you trust where they come from."
    ),
    PackageProblem.package_lock_invalid: "Select Update packages to make a new list.",
    PackageProblem.package_lock_outdated: "Select Update packages to accept new versions.",
    PackageProblem.packages_no_uv: "Install CLIO again: `uv` is part of it.",
    PackageProblem.packages_no_platform: "Use the plugin on Linux, macOS or Windows.",
    PackageProblem.packages_preparing: (
        "Try again when it is finished, or continue with work that does not need them."
    ),
    PackageProblem.packages_install_failed: _RETRY,
    PackageProblem.npm_registry_invalid: (
        "Correct `registry` in your .npmrc, or npm_config_registry, to an address such as https://npm.example.org/."
    ),
    PackageProblem.npm_packages_not_found: "Correct the plugin's `npm_requirements`.",
    PackageProblem.npm_no_network: (
        "Connect this computer to the internet once, or set its npm registry in .npmrc, and try "
        "again. CLIO keeps the packages, so later uses need no network."
    ),
    PackageProblem.npm_package_hash_mismatch: (
        "Do not use the plugin until its author, or who runs the registry, says why the file "
        "changed."
    ),
    PackageProblem.npm_lock_missing: (
        "Who publishes the plugin makes it again with `clio-agent plugin export`, which writes "
        "the list."
    ),
    PackageProblem.npm_lock_invalid: (
        "Who publishes the plugin makes it again with `clio-agent plugin export`. For a plugin "
        "file of yours, select Update packages."
    ),
    PackageProblem.npm_package_no_platform: (
        "Ask for a version that is, or use the plugin on another computer."
    ),
    PackageProblem.npm_packages_preparing: (
        "Try again when it is finished, or continue with work that does not need them."
    ),
    PackageProblem.npm_packages_install_failed: _RETRY,
}

_SIGN_IN = re.compile(r"(?<=://)[^/@\s]+@")


class PluginPackagesError(RuntimeError):
    """A plugin's packages cannot be used.

    Attributes:
        reason: What kind of problem it is.
        detail: What is wrong, in plain words. It never holds an index's user or password.
        fix: What to do about it.
    """

    def __init__(self, reason: PackageProblem, detail: str) -> None:
        self.reason = reason
        self.detail = _SIGN_IN.sub("", detail).strip()
        self.fix = _FIXES[reason]
        super().__init__(self.message)

    @classmethod
    def from_message(cls, reason: PackageProblem, message: str) -> PluginPackagesError:
        """The error whose :attr:`message` another process recorded."""

        return cls(reason, message.removesuffix(_FIXES[reason]))

    @property
    def message(self) -> str:
        """What is wrong and what to do about it."""

        return f"{self.detail} {self.fix}"

    @property
    def finding(self) -> Finding:
        """The problem as every surface shows what is wrong with a plugin."""

        return Finding(code=FindingCode.requirements_failed, message=self.detail, fix=self.fix)
