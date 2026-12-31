"""The exact packages a plugin's ``requirements`` stand for: one ``pylock.toml``.

:func:`resolve` asks the package index, with ``uv``, which versions of which packages meet a
plugin's requirements, and gives a :class:`Lock`: each package with its version, the address,
size and SHA-256 of its wheels. Nothing is downloaded but metadata, and no code of a package
runs: source packages and direct addresses are refused.

The lock is the text of a standard ``pylock.toml`` (PEP 751) as ``uv`` writes it, with a
``[tool.clio]`` table that says what it was made for. It is kept with the version of the
plugin the person accepted, so what is installed is what was accepted, on every computer.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import platform as host
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import cached_property
from pathlib import Path
from typing import Any

from packaging import tags
from packaging.pylock import Package, PackageWheel, Pylock, PylockValidationError
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import parse_wheel_filename

from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError
from clio_agent.runtime import own_downloads
from clio_agent.runtime.tool_isolation import uv_process_env
from clio_agent.runtime.uv_environments import clio_uv, no_window

__all__ = [
    "LOCK_FILE",
    "SHIPPED",
    "Lock",
    "LockPlatform",
    "LockedPackage",
    "authoring_requirements",
    "problem_of",
    "required_uv",
    "resolve",
    "running_python",
    "this_platform",
]

#: What the lock is called where it is kept.
LOCK_FILE = "pylock.toml"
#: Finding versions is a few requests for metadata; a hanging index must not hold a card.
_RESOLVE_S = 180.0
#: Seconds ``uv`` waits for an index that says nothing, each time it tries, unless the person set
#: another time. Its own 30 leaves a person without a network two minutes with an empty view.
_SILENT_INDEX_S = "10"


class LockPlatform(StrEnum):
    """A kind of computer a lock has wheels for."""

    linux_x64 = "linux-x64"
    linux_arm64 = "linux-arm64"
    macos_arm64 = "macos-arm64"
    macos_x64 = "macos-x64"
    windows_x64 = "windows-x64"
    windows_arm64 = "windows-arm64"


#: What CLIO is released for.
SHIPPED = (
    LockPlatform.linux_x64,
    LockPlatform.linux_arm64,
    LockPlatform.macos_arm64,
    LockPlatform.windows_x64,
)

#: ``sys_platform`` and ``platform_machine`` of each, as markers have them.
_MARKERS: Mapping[LockPlatform, tuple[str, str]] = {
    LockPlatform.linux_x64: ("linux", "x86_64"),
    LockPlatform.linux_arm64: ("linux", "aarch64"),
    LockPlatform.macos_arm64: ("darwin", "arm64"),
    LockPlatform.macos_x64: ("darwin", "x86_64"),
    LockPlatform.windows_x64: ("win32", "AMD64"),
    LockPlatform.windows_arm64: ("win32", "ARM64"),
}
#: ``os_name`` and ``platform_system`` of each ``sys_platform``.
_SYSTEMS = {"linux": ("posix", "Linux"), "darwin": ("posix", "Darwin"), "win32": ("nt", "Windows")}


def this_platform() -> LockPlatform:
    """The kind of computer CLIO runs on.

    Raises:
        PluginPackagesError: There are no packages for it.
    """

    here = (sys.platform, host.machine())
    for name, marker in _MARKERS.items():
        if marker == here:
            return name
    raise PluginPackagesError(
        PackageProblem.packages_no_platform,
        f"CLIO installs no Python packages for a plugin on {host.system()} {host.machine()}.",
    )


def running_python() -> str:
    """The Python that runs CLIO, and so a plugin's code, as ``3.14``."""

    return f"{sys.version_info.major}.{sys.version_info.minor}"


def authoring_requirements() -> tuple[Requirement, ...]:
    """What the part of ``clio`` a plugin is written with needs: pydantic, as CLIO needs it."""

    stated = map(Requirement, importlib.metadata.requires("clio-agent") or [])
    found = {f"{need.name}{need.specifier}" for need in stated if need.name == "pydantic"}
    return tuple(Requirement(text) for text in sorted(found))


@dataclass(frozen=True)
class LockedPackage:
    """One package a computer gets from a lock."""

    name: str
    version: str
    wheel: str
    #: Where the index has it.
    url: str
    #: Its SHA-256.
    sha256: str
    #: Bytes to download, or ``None`` where the index does not say.
    size: int | None
    #: The SHA-256 of each wheel of the package the lock accepts, for any computer.
    hashes: frozenset[str]


@dataclass(frozen=True)
class Lock:
    """An accepted list of packages: the text of its ``pylock.toml``.

    Attributes:
        text: The file's text. Two locks are the same one when their texts are.
        requirements: The plugin's requirements it was made from.
        python: The Python it is for, as ``3.14``.
        platforms: The kinds of computer it has wheels for.
    """

    text: str
    requirements: tuple[str, ...]
    python: str
    platforms: tuple[LockPlatform, ...]

    @classmethod
    def parse(cls, text: str) -> Lock:
        """Read a lock back.

        Raises:
            PluginPackagesError: It is no lock of CLIO's, or names anything but wheels of a
                package index with their SHA-256.
        """

        text = text.replace("\r\n", "\n")
        try:
            data = tomllib.loads(text)
            own = data["tool"]["clio"]
            lock = cls(
                text=text,
                requirements=tuple(map(str, own["requirements"])),
                python=str(own["python"]),
                platforms=tuple(map(LockPlatform, own["platforms"])),
            )
            for package in lock._content.packages:
                _only_wheels(package)
        except (KeyError, TypeError, ValueError, PylockValidationError) as exc:
            raise PluginPackagesError(
                PackageProblem.package_lock_invalid,
                f"The plugin's list of accepted packages ({LOCK_FILE}) cannot be used: {exc}.",
            ) from exc
        return lock

    @cached_property
    def digest(self) -> str:
        """The SHA-256 of the text."""

        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    @cached_property
    def _content(self) -> Pylock:
        return Pylock.from_dict(tomllib.loads(self.text))

    def covers(self, requirements: Iterable[str]) -> bool:
        """Whether it was made from exactly these requirements."""

        return set(map(str, map(Requirement, self.requirements))) == {
            str(Requirement(text)) for text in requirements
        }

    def outdated(self) -> str | None:
        """Why this CLIO cannot run a plugin with it: it was made for another Python or pydantic.
        ``None`` when it can."""

        if self.python != running_python():
            return (
                f"The plugin's packages were accepted for Python {self.python}, and CLIO now "
                f"runs Python {running_python()}."
            )
        if not self.requirements:
            return None
        has = {str(package.name): str(package.version) for package in self._content.packages}
        for need in authoring_requirements():
            if has.get(need.name, "") not in need.specifier:
                return (
                    f"The plugin's packages were accepted for another version of CLIO: this one "
                    f"needs {need}, and they have {has.get(need.name) or 'none'}."
                )
        return None

    def packages(self, platform: LockPlatform | None = None) -> tuple[LockedPackage, ...]:
        """What a computer of the kind ``platform`` (this one) installs.

        Raises:
            PluginPackagesError: A package has no wheel for it.
        """

        here = platform is None or (sys.platform, host.machine()) == _MARKERS[platform]
        wanted = platform or this_platform()
        # This computer is asked itself, so an old system library counts too.
        fits = tags.sys_tags() if here and self.python == running_python() else self._tags(wanted)
        select = tags.create_compatible_tags_selector(fits)
        found, missing = [], []
        for package in self._content.packages:
            if package.marker is not None and not package.marker.evaluate(
                self._environment(wanted), context="lock_file"
            ):
                continue
            wheels = package.wheels or ()
            wheel = next(select((w, parse_wheel_filename(w.filename)[-1]) for w in wheels), None)
            if wheel is None:
                missing.append(f"{package.name} {package.version}")
                continue
            found.append(
                LockedPackage(
                    package.name,
                    str(package.version),
                    wheel.filename,
                    str(wheel.url),
                    _sha256(wheel),
                    wheel.size,
                    frozenset(map(_sha256, wheels)),
                )
            )
        if missing or wanted not in self.platforms:
            which = ", ".join(missing) or ", ".join(self.requirements)
            raise PluginPackagesError(
                PackageProblem.package_no_wheel,
                f"There is no wheel for this kind of computer ({wanted.value}, "
                f"Python {self.python}) of: {which}.",
            )
        return tuple(found)

    def _environment(self, platform: LockPlatform) -> dict[str, Any]:
        system, machine = _MARKERS[platform]
        os_name, platform_system = _SYSTEMS[system]
        same = self.python == running_python()
        full = host.python_version() if same else f"{self.python}.0"
        return {
            "implementation_name": "cpython",
            "implementation_version": full,
            "os_name": os_name,
            "platform_machine": machine,
            "platform_python_implementation": "CPython",
            "platform_release": "",
            "platform_system": platform_system,
            "platform_version": "",
            "python_full_version": full,
            "python_version": self.python,
            "sys_platform": system,
            "extras": frozenset(),
            "dependency_groups": frozenset(),
        }

    def _tags(self, platform: LockPlatform) -> Iterator[tags.Tag]:
        """The wheels a present system of that kind takes."""

        major, minor = map(int, self.python.split("."))
        system, machine = _MARKERS[platform]
        if system == "linux":
            newest = [f"manylinux_2_{minor}_{machine}" for minor in range(42, 16, -1)]
            names = [*newest, f"manylinux2014_{machine}", f"linux_{machine}"]
        elif system == "darwin":
            names = list(tags.mac_platforms((26, 0), machine))
        else:
            names = [f"win_{machine.lower()}"]
        abi = f"cp{major}{minor}"
        yield from tags.cpython_tags((major, minor), [abi], names)
        yield from tags.compatible_tags((major, minor), abi, names)


def _only_wheels(package: Package) -> None:
    for wheel in package.wheels or ():
        parse_wheel_filename(wheel.filename)
        if not str(wheel.url or "").startswith(("https://", "http://")) or wheel.path:
            raise ValueError(f"{package.name} is not from a package index")
        if not re.fullmatch(r"[0-9a-f]{64}", _sha256(wheel)):
            raise ValueError(f"{package.name} has a wheel without its SHA-256")
    if package.vcs or package.directory or package.archive or not package.wheels:
        raise ValueError(f"{package.name} has no wheel")


def _sha256(wheel: PackageWheel) -> str:
    return str(wheel.hashes.get("sha256", ""))


def _checked(requirements: Iterable[str]) -> tuple[str, ...]:
    """The requirements, each a package of an index."""

    checked = []
    for text in requirements:
        try:
            need = Requirement(text)
        except InvalidRequirement as exc:
            raise PluginPackagesError(
                PackageProblem.requirement_invalid,
                f"`{text}` in `requirements` is not a Python package.",
            ) from exc
        if need.url:
            raise PluginPackagesError(
                PackageProblem.requirement_not_from_index,
                f"`{need.name}` in `requirements` is given as an address (`{need.url}`).",
            )
        checked.append(text)
    return tuple(checked)


def required_uv() -> str:
    """CLIO's ``uv``.

    Raises:
        PluginPackagesError: It is not there.
    """

    uv = clio_uv()
    if uv is None:
        raise PluginPackagesError(
            PackageProblem.packages_no_uv,
            "CLIO's installer for Python packages (`uv`) is missing.",
        )
    return uv


def resolve(
    requirements: Sequence[str],
    python: str | None = None,
    platforms: Collection[LockPlatform] | None = None,
) -> Lock:
    """The exact packages ``requirements`` stand for now.

    The packages must have wheels for this computer. The others in ``platforms`` for which
    some package has none are left out, and :attr:`Lock.platforms` says which are in: a plugin
    is not refused here because it cannot run elsewhere.

    Args:
        requirements: As the plugin states them, PEP 508 text.
        python: The Python its code runs with, as ``3.14``; the one that runs CLIO.
        platforms: The kinds of computer to look for; what CLIO is released for.

    Raises:
        PluginPackagesError: A requirement is refused, or no packages meet them all.
    """

    stated = _checked(requirements)
    python = python or running_python()
    here = this_platform()
    others = [name for name in platforms or SHIPPED if name is not here]
    if not stated:
        return _lock(_no_packages(python), stated, python, [here, *others])
    needs = [*stated, *map(str, authoring_requirements())]
    with tempfile.TemporaryDirectory(prefix="clio-lock-", ignore_cleanup_errors=True) as folder:
        request = _Request(Path(folder), needs, python, here, required_uv())
        wanted = [here, *others]
        try:
            text = request.ask(wanted)
        except PluginPackagesError as problem:
            if problem.reason is PackageProblem.packages_no_network or not others:
                raise
            # Another kind of computer may be what has no wheel: add them one at a time.
            wanted, text = [here], request.ask([here])
            for name in others:
                try:
                    text = request.ask([*wanted, name])
                except PluginPackagesError as other:
                    if other.reason is PackageProblem.packages_no_network:
                        raise
                    continue
                wanted.append(name)
    lock = _lock(text, stated, python, wanted)
    lock.packages()  # refused now when this very computer cannot use one of them
    return lock


def _lock(
    text: str, requirements: tuple[str, ...], python: str, platforms: Sequence[LockPlatform]
) -> Lock:
    in_order = [name.value for name in LockPlatform if name in platforms]
    own = (
        "\n[tool.clio]\n"
        f"python = {json.dumps(python)}\n"
        f"platforms = {json.dumps(in_order)}\n"
        f"requirements = {json.dumps(list(requirements), ensure_ascii=False)}\n"
    )
    return Lock.parse(text.replace("\r\n", "\n").rstrip("\n") + "\n" + own)


def _no_packages(python: str) -> str:
    """The lock of a plugin without requirements, made without an index."""

    return (
        'lock-version = "1.0"\ncreated-by = "clio"\n'
        f'requires-python = "=={python}.*"\npackages = []\n'
    )


@dataclass(frozen=True)
class _Request:
    """One set of requirements put to the package index, in a project of its own."""

    folder: Path
    needs: list[str]
    python: str
    here: LockPlatform
    uv: str

    def ask(self, platforms: Sequence[LockPlatform]) -> str:
        """The ``pylock.toml`` for those platforms."""

        def markers(names: Iterable[LockPlatform]) -> str:
            pairs = (_MARKERS[name] for name in names)
            return json.dumps(
                [f"sys_platform == '{s}' and platform_machine == '{m}'" for s, m in pairs]
            )

        (self.folder / "uv.lock").unlink(missing_ok=True)
        (self.folder / "pyproject.toml").write_text(
            '[project]\nname = "clio-plugin-packages"\nversion = "0"\n'
            f'requires-python = "=={self.python}.*"\n'
            f"dependencies = {json.dumps(self.needs, ensure_ascii=False)}\n"
            "[tool.uv]\npackage = false\nno-build = true\n"
            f"environments = {markers(platforms)}\n"
            f"required-environments = {markers([self.here])}\n",
            encoding="utf-8",
        )
        python = sys.executable if self.python == running_python() else self.python
        self._run("lock", "--no-build", "--python", python)
        self._run(
            *("export", "--frozen", "--quiet", "--format", "pylock.toml", "--no-header"),
            *("--no-emit-project", "--python", python, "--output-file", LOCK_FILE),
        )
        return (self.folder / LOCK_FILE).read_text(encoding="utf-8")

    def _run(self, *arguments: str) -> None:
        env = {
            "UV_HTTP_TIMEOUT": _SILENT_INDEX_S,
            **uv_process_env(),
            "UV_CACHE_DIR": str(self.folder / "cache"),
        }
        try:
            ran = own_downloads.run(
                [self.uv, *arguments],
                timeout=_RESOLVE_S,
                cwd=self.folder,
                env=env,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                **no_window(),
            )
        except subprocess.TimeoutExpired as exc:
            raise PluginPackagesError(
                PackageProblem.packages_no_network,
                f"The package index gave no answer within {_RESOLVE_S:.0f} seconds.",
            ) from exc
        except OSError as exc:
            raise PluginPackagesError(
                PackageProblem.packages_install_failed, f"`uv` could not be started: {exc}."
            ) from exc
        if ran.returncode:
            raise problem_of(ran.stderr)


#: How ``uv`` says that a package has no wheel to use, with the package.
_NO_WHEEL = re.compile(
    r"(?:Because|and) (?:only |all versions of )?([\w.-]+?)(?:[=<>!~]\S*)? ha(?:s|ve) no\s[^,]*?wheels"
)
_UNREACHED = re.compile(r"Failed to fetch|error sending request|dns error|Request failed after")
_MISMATCH = re.compile(r"(?:Hash|Size) mismatch for `([^`]+)`")


def problem_of(said: str) -> PluginPackagesError:
    """The typed problem in what ``uv`` wrote when it failed."""

    if found := _MISMATCH.search(said):
        return PluginPackagesError(
            PackageProblem.package_hash_mismatch,
            f"The download of {found[1]} is not the file that was accepted.",
        )
    if _UNREACHED.search(said):
        address = re.search(r"Failed to fetch: `?(\S+?)`?\s", said)
        return PluginPackagesError(
            PackageProblem.packages_no_network,
            f"The package index did not answer{f' ({address[1]})' if address else ''}.",
        )
    if "No solution found" not in said:
        return PluginPackagesError(
            PackageProblem.packages_install_failed,
            f"The packages could not be installed: {_plain(said)[-2000:]}",
        )
    if found := _NO_WHEEL.search(said):
        if " no usable wheels" in " ".join(found[0].split()):
            return PluginPackagesError(
                PackageProblem.package_source_only,
                f"{found[1]} has no wheel for this Python: it comes only as source.",
            )
        return PluginPackagesError(
            PackageProblem.package_no_wheel,
            f"{found[1]} has no wheel for this kind of computer and Python {running_python()}.",
        )
    return PluginPackagesError(
        PackageProblem.packages_not_found,
        f"No versions meet the plugin's requirements: {_plain(said)[:2000]}",
    )


def _plain(said: str) -> str:
    """What ``uv`` gave as the causes, without its marks and hints."""

    causes = said.partition("cause:")[2] or said.partition("error:")[2] or said
    text = " ".join(causes.partition("\nhint:")[0].split()).replace("cause: ", "")
    text = text.replace("your project's requirements", "the requirements")
    text = text.replace("your project", "the plugin")
    return text if text.endswith(".") else f"{text}."
