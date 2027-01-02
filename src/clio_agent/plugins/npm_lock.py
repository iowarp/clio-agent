"""The exact npm packages a plugin's ``npm_requirements`` bring: one ``npm-lock.json``.

It is a ``package-lock.json`` of npm's own (``lockfileVersion`` 3): each package of the whole tree
with its place in ``node_modules``, its version, its address and the SHA-512 the registry states.
``npm ci`` reads it too. Beside npm's fields a package has ``unpackedSize``, for the card.

:func:`clio_agent.plugins.npm_resolve.resolve` makes it, ``clio plugin export`` writes it into the
package, and a version of a plugin file is kept with it. What is installed is what it lists. It
names every kind of computer's packages, and :meth:`NpmLock.packages` those of one.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import platform as host
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from clio._npm import NpmPackage, parse_npm
from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError

__all__ = ["NPM_LOCK_FILE", "LockedNpmPackage", "NpmLock", "brought_lock"]

#: What the lock is called, in a package and beside a version.
NPM_LOCK_FILE = "npm-lock.json"
_NAME = r"(?:@[A-Za-z0-9~-][A-Za-z0-9._~-]*/)?[A-Za-z0-9~_-][A-Za-z0-9._~-]*"
_PLACE = re.compile(rf"node_modules/{_NAME}(?:/node_modules/{_NAME})*")
_CPU = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}


@dataclass(frozen=True)
class LockedNpmPackage:
    """One package a computer gets from a lock."""

    #: Where it goes, as ``node_modules/a/node_modules/b``.
    place: str
    name: str
    version: str
    #: Where the registry has it.
    url: str
    #: The SHA-512 of the download, in hexadecimal.
    sha512: str
    #: Bytes on disk, or ``None`` where the registry does not say.
    size: int | None
    #: It states a script for npm to run when it is installed. CLIO runs none.
    has_script: bool


@dataclass(frozen=True)
class NpmLock:
    """An accepted tree of npm packages: the text of its ``npm-lock.json``.

    Attributes:
        text: The file's text. Two locks are the same one when their texts are.
        requirements: The plugin's ``npm_requirements`` it was made from.
    """

    text: str
    requirements: tuple[str, ...]

    @classmethod
    def parse(cls, text: str) -> NpmLock:
        """Read a lock back.

        Raises:
            PluginPackagesError: It is no lock, or names anything but packages of a registry with
                their SHA-512.
        """

        text = text.replace("\r\n", "\n")
        try:
            data = json.loads(text)
            if data["lockfileVersion"] != 3:
                raise ValueError("it is not of npm's lockfileVersion 3")
            stated = data["packages"][""].get("dependencies") or {}
            found = tuple(str(NpmPackage(name, version)) for name, version in stated.items())
            for one in found:
                parse_npm(one)
            lock = cls(text, found)
            for place, row in lock._rows.items():
                _checked(place, row)
            if missing := [one for one in stated if f"node_modules/{one}" not in lock._rows]:
                raise ValueError(f"{missing[0]} is not in it")
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise PluginPackagesError(
                PackageProblem.npm_lock_invalid,
                f"The plugin's list of npm packages ({NPM_LOCK_FILE}) cannot be used: {exc}.",
            ) from exc
        return lock

    @cached_property
    def digest(self) -> str:
        """The SHA-256 of the text."""

        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    @cached_property
    def _rows(self) -> Mapping[str, Mapping[str, Any]]:
        packages = json.loads(self.text)["packages"]
        return {place: row for place, row in packages.items() if place}

    def covers(self, requirements: Iterable[str]) -> bool:
        """Whether it was made from exactly these requirements."""

        return set(self.requirements) == {str(parse_npm(text)) for text in requirements}

    def packages(self) -> tuple[LockedNpmPackage, ...]:
        """What this computer installs, the outer packages first.

        Raises:
            PluginPackagesError: A package it cannot do without is not for this computer.
        """

        found: list[LockedNpmPackage] = []
        left_out: list[str] = []
        for place, row in sorted(self._rows.items()):
            if any(place.startswith(f"{outer}/") for outer in left_out):
                continue
            name = str(row.get("name") or place.rpartition("node_modules/")[2])
            if not _fits(row):
                if not row.get("optional"):
                    raise PluginPackagesError(
                        PackageProblem.npm_package_no_platform,
                        f"{name} {row['version']} is not for this kind of computer "
                        f"({host.system()} {host.machine()}).",
                    )
                left_out.append(place)
                continue
            found.append(
                LockedNpmPackage(
                    place=place,
                    name=name,
                    version=str(row["version"]),
                    url=str(row["resolved"]),
                    sha512=sha512_of(str(row["integrity"])),
                    size=row.get("unpackedSize"),
                    has_script=bool(row.get("hasInstallScript")),
                )
            )
        return tuple(found)

    def size(self) -> int | None:
        """About how many bytes it takes on this computer: of old packages the registry does not
        say, and they are small. ``None`` when it says of none."""

        sizes = [package.size for package in self.packages() if package.size is not None]
        return sum(sizes) if sizes else None

    def hosts(self) -> tuple[str, ...]:
        """The computers its packages come from."""

        return tuple(sorted({urlsplit(row["resolved"]).netloc for row in self._rows.values()}))


def brought_lock(root: Path, requirements: Iterable[str]) -> NpmLock | None:
    """The lock a plugin package brings for exactly ``requirements``.

    Raises:
        PluginPackagesError: The file cannot be used.
    """

    try:
        text = (root / NPM_LOCK_FILE).read_text(encoding="utf-8")
    except OSError:
        return None
    lock = NpmLock.parse(text)
    return lock if lock.covers(requirements) else None


def sha512_of(integrity: str) -> str:
    """The SHA-512 in an ``integrity`` field, in hexadecimal.

    Raises:
        ValueError: It has none.
    """

    for part in integrity.split():
        kind, _, value = part.partition("-")
        if kind == "sha512":
            try:
                digest = base64.b64decode(value.partition("?")[0], validate=True)
            except binascii.Error:
                break
            if len(digest) == 64:
                return digest.hex()
    raise ValueError("no SHA-512")


def _checked(place: str, row: Mapping[str, Any]) -> None:
    if not _PLACE.fullmatch(place) or "/../" in place or "/./" in place:
        raise ValueError(f"{place!r} is no place in node_modules")
    if row.get("link") or not str(row.get("resolved", "")).startswith(("https://", "http://")):
        raise ValueError(f"{place} is not from an npm registry")
    if "@" in urlsplit(row["resolved"]).netloc:
        raise ValueError(f"the address of {place} holds a sign-in")
    if not str(row["version"]):
        raise ValueError(f"{place} has no version")
    try:
        sha512_of(str(row.get("integrity", "")))
    except ValueError as exc:
        raise ValueError(f"{place} is listed without its SHA-512") from exc


def _fits(row: Mapping[str, Any]) -> bool:
    """Whether a package is for this computer, by the ``os``, ``cpu`` and ``libc`` it states."""

    machine = host.machine().lower()
    here = {
        "os": sys.platform,
        "cpu": _CPU.get(machine, machine),
        "libc": ("glibc" if host.libc_ver()[0] == "glibc" else "musl")
        if sys.platform == "linux"
        else "",
    }
    return all(_allows(row.get(field), value) for field, value in here.items())


def _allows(stated: Any, here: str) -> bool:
    if not stated or not here:
        return True
    words = [stated] if isinstance(stated, str) else [str(word) for word in stated]
    refused = [word[1:] for word in words if word.startswith("!")]
    wanted = [word for word in words if not word.startswith("!")]
    return here not in refused and (not wanted or here in wanted or "any" in wanted)
