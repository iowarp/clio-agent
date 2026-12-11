"""Strict name and version-specifier validation for runtime packages."""

from __future__ import annotations

import re

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from clio_agent.runtime.runtime_packages.models import EcosystemId

# PEP 508 distribution name (no extras, no URLs, no paths, no leading/trailing punctuation).
_PEP508_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
_PEP503_NORMALIZE = re.compile(r"[-_.]+")

# npm package name (unscoped or @scope/name), lowercase URL-safe characters only.
_NPM_NAME = re.compile(r"^(?:@[a-z0-9~][a-z0-9._~-]*/)?[a-z0-9~][a-z0-9._~-]*$")

# npm semver version or range specifier (no URLs, paths, git specs, or flags).
_NPM_SEMVER = re.compile(
    r"^(?:[<>]=?|[~^=])?\s*(?:v)?(?:\d+|x|X|\*)(?:\.(?:\d+|x|X|\*)){0,2}"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)

_FORBIDDEN_SUBSTRINGS = ("://", "\\", "[", "]", ";", "\0", "\n", "\r", "..")


def canonical_name(ecosystem: EcosystemId, name: str) -> str:
    """Return the normalized comparison key for a package in ``ecosystem``."""
    stripped = name.strip()
    if ecosystem == "python":
        return _PEP503_NORMALIZE.sub("-", stripped).lower()
    if ecosystem == "browser":
        return stripped.lower()
    return stripped


def _reject_forbidden(value: str, label: str) -> None:
    if any(bad in value for bad in _FORBIDDEN_SUBSTRINGS):
        raise ValueError(f"Invalid {label}: URLs, paths, and extras are not allowed")
    if value.startswith("-"):
        raise ValueError(f"Invalid {label}: options and flags are not allowed")


def validate_package_name(ecosystem: EcosystemId, raw_name: str) -> str:
    """Validate and return a clean package name, raising ``ValueError`` on rejection."""
    name = raw_name.strip()
    if not name or len(name) > 214:
        raise ValueError("Package name must be between 1 and 214 characters")
    _reject_forbidden(name, "package name")
    if any(ch.isspace() for ch in name):
        raise ValueError("Package name cannot contain whitespace")

    if ecosystem == "python":
        if "/" in name or "@" in name or ":" in name:
            raise ValueError(
                "Python package name must be a plain PEP 508 name without URLs or paths"
            )
        if not _PEP508_NAME.fullmatch(name):
            raise ValueError(f"Invalid Python package name: {name!r}")
        return name

    if ecosystem == "npm":
        if ":" in name or name.startswith(".") or name.startswith("_"):
            raise ValueError("npm package name must be a registry package name, not a URL or path")
        if "@" in name[1:]:
            raise ValueError("Pass the npm version in the 'version' field, not inside 'name'")
        if not _NPM_NAME.fullmatch(name):
            raise ValueError(f"Invalid npm package name: {name!r}")
        return name

    if ecosystem == "browser":
        lowered = name.lower()
        if lowered != "chromium":
            raise ValueError("Only the bundled 'chromium' browser is managed here")
        return "chromium"

    raise ValueError(f"Unsupported ecosystem: {ecosystem!r}")


def validate_version_specifier(ecosystem: EcosystemId, raw_version: str | None) -> str | None:
    """Validate an optional version specifier; reject URLs, paths, and extras."""
    if raw_version is None:
        return None
    version = raw_version.strip()
    if not version:
        return None
    if len(version) > 128:
        raise ValueError("Version specifier is too long")
    _reject_forbidden(version, "version specifier")
    if "@" in version or "/" in version or ":" in version:
        raise ValueError("Version must be a version specifier, not a URL or path")

    if ecosystem == "browser":
        raise ValueError("Chromium uses the pinned Playwright release; omit the version field")

    if ecosystem == "python":
        # Accept either a PEP 440 specifier (e.g. "==1.2.3", ">=1.0,<2.0") or a bare version ("1.2.3").
        try:
            spec = SpecifierSet(version)
            if str(spec):
                return str(spec)
        except InvalidSpecifier:
            pass
        try:
            parsed = Version(version)
            return f"=={parsed}"
        except InvalidVersion as exc:
            raise ValueError(f"Invalid Python version specifier: {version!r}") from exc

    if ecosystem == "npm":
        # Support simple semver ranges joined by whitespace or "||" (e.g. "^1.2.0", ">=1.0.0 <2.0.0").
        branches = [branch.strip() for branch in version.split("||")]
        if not branches or any(not b for b in branches):
            raise ValueError(f"Invalid npm version specifier: {version!r}")
        for branch in branches:
            parts = [part.strip() for part in branch.split() if part.strip()]
            if not parts:
                raise ValueError(f"Invalid npm version specifier: {version!r}")
            for part in parts:
                if not _NPM_SEMVER.fullmatch(part):
                    raise ValueError(f"Invalid npm version specifier: {version!r}")
        return version

    raise ValueError(f"Unsupported ecosystem: {ecosystem!r}")
