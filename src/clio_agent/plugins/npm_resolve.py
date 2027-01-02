"""Find the whole tree of npm packages a plugin's ``npm_requirements`` bring.

:func:`resolve` asks the registry what each package needs and which versions there are, and places
them as npm does: a package as far out in ``node_modules`` as it can go, and one that two packages
need in versions that do not fit together once for each. Only the registry's records are read;
nothing of a package is downloaded, and nothing of one runs.

What a package names as its peers comes along when it is not there, as since npm 7. What it names
as optional is left out where it cannot be had, and stays in the lock for the computers it is for.
Anything that is not a version of the registry (an address, a Git repository, a folder) is refused.
"""

from __future__ import annotations

import json
import time
from collections import deque
from collections.abc import Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from clio._npm import parse_npm
from clio_agent.plugins import npm_ranges
from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError
from clio_agent.plugins.npm_lock import NpmLock, sha512_of
from clio_agent.plugins.npm_registry import NpmRegistry, registry
from clio_agent.runtime import trace

__all__ = ["resolve"]

#: More packages than any page or tool needs; a tree this large is a mistake.
_MOST = 2000
#: What is copied from the registry's record into the lock, as npm writes it.
_COPIED = (
    *("dependencies", "optionalDependencies", "peerDependencies", "peerDependenciesMeta"),
    *("bundleDependencies", "bin", "engines", "os", "cpu", "libc", "deprecated"),
    "hasInstallScript",
)


@dataclass
class _Node:
    """A package in its place, or the root."""

    name: str
    version: str = ""
    #: The registry's record of this version.
    said: dict[str, Any] = field(default_factory=dict)
    parent: _Node | None = None
    inside: dict[str, _Node] = field(default_factory=dict)
    #: What it is called in the registry, where its place has another name.
    real: str = ""
    optional: bool = False

    @property
    def place(self) -> str:
        """Its key in the lock."""

        above = f"{self.parent.place}/" if self.parent and self.parent.parent else ""
        return f"{above}node_modules/{self.name}" if self.parent else ""

    def found(self, name: str) -> _Node | None:
        """What Node.js finds as ``name`` from here."""

        at: _Node | None = self
        while at is not None:
            if name in at.inside:
                return at.inside[name]
            at = at.parent
        return None

    def all(self) -> Iterator[_Node]:
        """It and everything in it."""

        yield self
        for node in self.inside.values():
            yield from node.all()


@dataclass(frozen=True)
class _Need:
    """One thing a package asks for."""

    name: str
    #: Its name in the registry, for an alias (``npm:other@^4``).
    real: str
    range: str
    optional: bool = False
    peer: bool = False


def resolve(requirements: Sequence[str], source: NpmRegistry | None = None) -> NpmLock:
    """The exact packages ``requirements`` bring now.

    Args:
        requirements: As the plugin states them, ``name@version``.
        source: The registry; the one this computer is set up for.

    Raises:
        PluginPackagesError: A package or version does not exist, packages do not fit together, or
            the registry does not answer.
    """

    stated = [parse_npm(text) for text in requirements]
    if not stated:
        raise ValueError("no requirements")
    tree = _Tree(source or registry())
    tree.fill([_Need(one.name, one.name, one.version) for one in stated])
    rows: dict[str, Any] = {
        "": {"dependencies": {one.name: one.version for one in sorted(stated)}},
    }
    for node in sorted(tree.root.all(), key=lambda node: node.place):
        if node.parent is not None:
            rows[node.place] = _row(node)
    text = json.dumps(
        {
            "name": "clio-plugin-packages",
            "lockfileVersion": 3,
            "requires": True,
            "packages": rows,
        },
        indent=2,
        ensure_ascii=False,
    )
    lock = NpmLock.parse(text + "\n")
    lock.packages()  # refused now when this very computer cannot use one of them
    return lock


def _row(node: _Node) -> dict[str, Any]:
    dist = node.said["dist"]
    row: dict[str, Any] = {"name": node.real} if node.real != node.name else {}
    row |= {
        "version": node.version,
        "resolved": dist["tarball"],
        "integrity": dist["integrity"],
    }
    row |= {"optional": True} if node.optional else {}
    row |= {key: value for key in _COPIED if (value := node.said.get(key))}
    if isinstance(size := dist.get("unpackedSize"), int):
        row["unpackedSize"] = size
    return row


class _Tree:
    """The packages placed so far."""

    def __init__(self, source: NpmRegistry) -> None:
        self.root = _Node("")
        self._records = _Records(source)
        self._count = 0

    def fill(self, needs: list[_Need]) -> None:
        """Place what the plugin states, and all that brings along."""

        self._records.load(need.real for need in needs)
        waiting: deque[_Node] = deque()
        for need in needs:
            waiting.extend(self._place(self.root, need))
        while waiting:
            level = list(waiting)
            waiting.clear()
            # One request for each package, those of a level together.
            self._records.load(need.real for node in level for need in _needs(node))
            for node in level:
                for need in _needs(node):
                    waiting.extend(self._place(node, need))
        stated = {need.name for need in needs}
        strict = self._with_peers(stated)
        for node in list(self.root.all()):
            if node.parent is not None:
                self._check(node, strict=id(node) in strict)
        self._mark_optional(stated)

    def _place(self, node: _Node, need: _Need) -> list[_Node]:
        """Have ``node`` find what it needs; the packages that took."""

        start = node.parent if need.peer and node.parent is not None else node
        there = start.found(need.name)
        if there is not None and (need.peer or self._meets(there, need)):
            return []  # a peer of another version is told of at the end, where all is placed
        try:
            version, said = self._records.version(need)
        except PluginPackagesError as problem:
            if need.optional and problem.reason is PackageProblem.npm_packages_not_found:
                return []
            raise
        target = self.root if there is None else start
        if need.name in target.inside:
            raise _conflict(node, need, target.inside[need.name])
        self._count += 1
        if self._count > _MOST:
            raise PluginPackagesError(
                PackageProblem.npm_packages_not_found,
                f"The packages bring more than {_MOST} others along.",
            )
        made = _Node(need.name, version, said, target, real=need.real)
        target.inside[need.name] = made
        return [made]

    @staticmethod
    def _meets(there: _Node, need: _Need) -> bool:
        if there.real != need.real:
            return False
        try:
            return npm_ranges.meets(there.version, need.range)
        except ValueError:
            return need.range == "latest" or need.range == there.version

    def _with_peers(self, stated: set[str]) -> set[int]:
        """The stated packages and those they want beside them, which are the author's to choose."""

        found: set[int] = set()
        waiting = [self.root.inside[name] for name in stated]
        while waiting:
            node = waiting.pop()
            if id(node) in found or node.parent is None:
                continue
            found.add(id(node))
            peers = (node.parent.found(need.name) for need in _needs(node) if need.peer)
            waiting.extend(peer for peer in peers if peer is not None)
        return found

    def _check(self, node: _Node, *, strict: bool) -> None:
        """Refuse what does not fit together. Without ``strict`` a peer of another version is
        used as it is, as npm does: the plugin's author cannot correct it here."""

        for need in _needs(node):
            start = node.parent if need.peer and node.parent is not None else node
            there = start.found(need.name)
            if there is None:
                if need.optional:
                    continue
                raise _conflict(node, need, None)
            if self._meets(there, need) or need.optional:
                continue
            if strict or not need.peer:
                raise _conflict(node, need, there)
            trace.event(
                "PLUGIN-ENV", "npm peer_overridden: %s", _conflict(node, need, there).detail
            )

    def _mark_optional(self, stated: set[str]) -> None:
        """Mark what nothing needs but optional packages: a computer may go without it."""

        needed: set[int] = set()
        waiting = [node for node in self.root.inside.values() if node.name in stated]
        while waiting:
            node = waiting.pop()
            if id(node) in needed:
                continue
            needed.add(id(node))
            for need in _needs(node):
                start = node.parent if need.peer and node.parent is not None else node
                if not need.optional and (there := start.found(need.name)) is not None:
                    waiting.append(there)
        for node in self.root.all():
            node.optional = node.parent is not None and id(node) not in needed


def _needs(node: _Node) -> list[_Need]:
    """What a package asks for, without what its own file holds already."""

    said = node.said
    held = said.get("bundleDependencies") or said.get("bundledDependencies") or []
    if held is True:
        held = list(said.get("dependencies") or {})
    optional = said.get("optionalDependencies") or {}
    meta = said.get("peerDependenciesMeta") or {}
    found = [
        _need(name, wanted, optional=name in optional)
        for name, wanted in {**(said.get("dependencies") or {}), **optional}.items()
        if name not in held
    ]
    found += [
        _need(name, wanted, peer=True)
        for name, wanted in (said.get("peerDependencies") or {}).items()
        if not (meta.get(name) or {}).get("optional")
    ]
    return found


def _need(name: str, wanted: str, *, optional: bool = False, peer: bool = False) -> _Need:
    real = name
    if wanted.startswith("npm:"):
        alias = wanted.removeprefix("npm:")
        at = alias.rfind("@")
        real, wanted = (alias[:at], alias[at + 1 :]) if at > 0 else (alias, "*")
    return _Need(name, real, wanted, optional, peer)


def _conflict(node: _Node, need: _Need, there: _Node | None) -> PluginPackagesError:
    has = f"{there.real} {there.version} is there" if there else "it is not there"
    return PluginPackagesError(
        PackageProblem.npm_packages_not_found,
        f"{node.real} {node.version} needs {need.real} {need.range}, and {has}.",
    )


class _Records:
    """What the registry says of packages, each asked for once."""

    def __init__(self, source: NpmRegistry) -> None:
        self._source = source
        self._found: dict[str, dict[str, Any] | None] = {}
        self._until = time.monotonic() + 180.0

    def load(self, names: Iterable[str]) -> None:
        """Ask for those not asked for yet, several at a time."""

        wanted = sorted({name for name in names if name not in self._found})
        if not wanted:
            return
        if time.monotonic() > self._until:
            raise PluginPackagesError(
                PackageProblem.npm_no_network, "The npm registry answers too slowly."
            )
        with ThreadPoolExecutor(max_workers=min(8, len(wanted))) as threads:
            answers = list(threads.map(self._source.package, wanted))
        self._found.update(zip(wanted, answers, strict=True))

    def version(self, need: _Need) -> tuple[str, dict[str, Any]]:
        """The version npm takes for ``need``, and the registry's record of it.

        Raises:
            PluginPackagesError: There is none.
        """

        found = self._found.get(need.real)
        if found is None:
            raise _absent(f"The npm registry at {self._source.host} has no package {need.real}.")
        versions, tags = found["versions"], found.get("dist-tags") or {}
        try:
            version = str(tags[need.range]) if need.range in tags else _best(versions, tags, need)
        except ValueError:
            raise _absent(
                f"{need.real} is asked for as {need.range!r}, which is no version of the registry."
            ) from None
        if version is None or version not in versions:
            raise _absent(f"{need.real} has no version {need.range}.")
        said = versions[version]
        try:
            sha512_of(str(said["dist"]["integrity"]))
        except (KeyError, ValueError):
            raise _absent(
                f"The registry states no SHA-512 for {need.real} {version}, so CLIO cannot tell "
                "whether a download is that file."
            ) from None
        return version, said


def _best(versions: Mapping[str, Any], tags: Mapping[str, str], need: _Need) -> str | None:
    """The version for a range, one its author withdrew only where no other meets it."""

    current = [version for version, said in versions.items() if not said.get("deprecated")]
    latest = str(tags.get("latest") or "")
    return npm_ranges.best(
        current, need.range, latest if latest in current else ""
    ) or npm_ranges.best(versions, need.range)


def _absent(message: str) -> PluginPackagesError:
    return PluginPackagesError(PackageProblem.npm_packages_not_found, message)
