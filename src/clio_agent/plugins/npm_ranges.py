"""The version ranges npm packages state for what they need, and which version meets them.

The grammar of npm's ``semver``: ``^1.2.3``, ``~1.2``, ``1.x``, ``>=1.2 <3``, ``1.2 - 2.3``,
``a || b``. A version with a prerelease tag meets a range only where the range names a prerelease
of the same three numbers.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import total_ordering

__all__ = ["NpmVersion", "best", "meets"]

_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?")
_PARTIAL = (
    r"[v=\s]*(?P<{0}major>\d+|[xX*])(?:\.(?P<{0}minor>\d+|[xX*]))?"
    r"(?:\.(?P<{0}patch>\d+|[xX*]))?(?:-(?P<{0}pre>[0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?"
)
_HYPHEN = re.compile(rf"\s*{_PARTIAL.format('a')}\s+-\s+{_PARTIAL.format('b')}\s*")
_COMPARATOR = re.compile(rf"(?P<op>>=|<=|>|<|=|\^|~>?)?\s*{_PARTIAL.format('')}(?=\s|$)")


@total_ordering
@dataclass(frozen=True)
class NpmVersion:
    """A version, in the order npm gives versions."""

    numbers: tuple[int, int, int]
    pre: tuple[str, ...] = ()

    @classmethod
    def parse(cls, text: str) -> NpmVersion | None:
        """``text`` as a version; ``None`` when it is none."""

        found = _VERSION.fullmatch(text.strip())
        if found is None:
            return None
        numbers = (int(found[1]), int(found[2]), int(found[3]))
        return cls(numbers, tuple(found[4].split(".")) if found[4] else ())

    def _key(self) -> tuple[tuple[int, int, int], bool, tuple[tuple[int, int, str], ...]]:
        rows = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in self.pre)
        return self.numbers, not self.pre, rows

    def __lt__(self, other: NpmVersion) -> bool:
        """Whether it is older."""

        return self._key() < other._key()


type _Bound = tuple[str, NpmVersion]

#: Below every version: what a range that nothing meets asks for.
_NOTHING = ("<", NpmVersion((0, 0, 0), ("0",)))


def _part(text: str | None) -> int | None:
    return None if text is None or text in "xX*" else int(text)


def _bounds(op: str, found: dict[str, str | None], at: str = "") -> list[_Bound]:
    """One comparator as lower and upper bounds."""

    major, minor, patch = (_part(found[at + part]) for part in ("major", "minor", "patch"))
    pre = tuple((found[f"{at}pre"] or "").split(".")) if found[f"{at}pre"] else ()
    if major is None:
        return [_NOTHING] if op in ("<", ">") else []
    low = NpmVersion((major, minor or 0, patch or 0), pre if patch is not None else ())
    if minor is None:
        above = (major + 1, 0, 0)
    elif patch is None:
        above = (major, minor + 1, 0)
    else:
        above = (major, minor, patch + 1)
    # A prerelease of the version above is above the range too.
    end: _Bound = ("<", NpmVersion(above, ("0",)))
    whole = minor is not None and patch is not None
    match op:
        case ">=" | "<":
            return [(op, low if whole or op == ">=" else NpmVersion(low.numbers, ("0",)))]
        case ">":
            return [(">", low)] if whole else [(">=", NpmVersion(above))]
        case "<=":
            return [("<=", low)] if whole else [end]
        case "^":
            if major or minor is None:
                above = (major + 1, 0, 0)
            elif minor or patch is None:
                above = (major, minor + 1, 0)
            return [(">=", low), ("<", NpmVersion(above, ("0",)))]
        case "~" | "~>":
            if minor is not None:
                above = (major, minor + 1, 0)
            return [(">=", low), ("<", NpmVersion(above, ("0",)))]
    return [("=", low)] if whole else [(">=", low), end]


def _sets(wanted: str) -> Iterable[list[_Bound]]:
    """The alternatives of a range, each a list of bounds that all hold.

    Raises:
        ValueError: It is no range of versions, such as an address.
    """

    for text in wanted.split("||"):
        if (found := _HYPHEN.fullmatch(text)) is not None:
            named = found.groupdict()
            yield [*_bounds(">=", named, "a"), *_bounds("<=", named, "b")]
            continue
        bounds: list[_Bound] = []
        text = text.strip()
        while text:
            one = _COMPARATOR.match(text)
            if one is None:
                raise ValueError(f"{wanted!r} is no range of versions")
            bounds += _bounds(one["op"] or "", one.groupdict())
            text = text[one.end() :].strip()
        yield bounds


def _holds(version: NpmVersion, bound: _Bound) -> bool:
    op, than = bound
    match op:
        case ">=":
            return version >= than
        case ">":
            return version > than
        case "<=":
            return version <= than
        case "<":
            return version < than
    return version == than


def meets(version: str, wanted: str) -> bool:
    """Whether ``version`` meets the range ``wanted``.

    Raises:
        ValueError: ``wanted`` is no range of versions.
    """

    found = NpmVersion.parse(version)
    if found is None:
        return False
    for bounds in _sets(wanted):
        if not all(_holds(found, bound) for bound in bounds):
            continue
        if not found.pre or any(
            than.pre and than.pre != ("0",) and than.numbers == found.numbers for _, than in bounds
        ):
            return True
    return False


def best(versions: Iterable[str], wanted: str, latest: str = "") -> str | None:
    """The version npm takes for ``wanted``: the one tagged ``latest`` when it meets it, else the
    newest that does. ``None``: none does.

    Raises:
        ValueError: ``wanted`` is no range of versions.
    """

    if latest and meets(latest, wanted):
        return latest
    found = [(parsed, v) for v in versions if (parsed := NpmVersion.parse(v)) and meets(v, wanted)]
    return max(found)[1] if found else None
