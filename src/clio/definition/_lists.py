"""What the modules of this package share: reading a list, and saying where a part is."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from clio._paths import Place, place_of
from clio._rules import path_problem
from clio.definition import Owner, attributes, declared, owner_of, refuse
from clio.errors import PluginProblem

# --------------------------------------------------------------------------- #
# checking
# --------------------------------------------------------------------------- #


def a_list(owner: type, name: str, value: Any, what: str) -> list[Any]:
    """``value``, which must be a list; ``what`` says of what."""

    if not isinstance(value, list | tuple):
        raise refuse(owner, f"{owner.__name__}.{name} must be a list of {what}; got {value!r}")
    return list(value)


def is_a(entry: Any, holds: tuple[type, ...]) -> bool:
    """Whether ``entry`` is one of ``holds``, or a class below one of them."""

    return isinstance(entry, holds) or (isinstance(entry, type) and issubclass(entry, holds))


def wrong(owner: type, name: str, entry: Any, advice: str) -> Exception:
    """The error of an ``entry`` that ``name`` cannot hold. When another list holds such a
    part, that is what it says, in place of ``advice``."""

    problem = None
    for other, module in attributes(owner_of(owner)).items():
        if other != name and is_a(entry, getattr(module, "HOLDS", ())):
            advice, problem = f"which belongs in {other}", PluginProblem.plugin_part_wrong_kind
            break
    shown = f"{owner.__name__}.{name} holds {_shown(entry)}, {advice}"
    return refuse(owner, shown, problem=problem)


def _shown(entry: Any) -> str:
    """A decorated function by its name: its ``repr`` has an address and no meaning."""

    function = getattr(entry, "function", None)
    return function.__name__ if inspect.isfunction(function) else repr(entry)


def unique(owner: type, name: str, keys: Iterable[str], what: str) -> None:
    """Refuse two entries with the same key."""

    seen: set[str] = set()
    for key in keys:
        if key in seen:
            raise refuse(owner, f"{owner.__name__}.{name} has two {what} {key!r}")
        seen.add(key)


def parts_of(
    owner: type, name: str, value: Any, holds: type, what: str, key: Callable[[Any], str]
) -> None:
    """Check a list of one type whose entries have a name each; ``what`` is one of them."""

    entries = a_list(owner, name, value, f"{what}s")
    for entry in entries:
        if not is_a(entry, (holds,)):
            raise wrong(owner, name, entry, f"which is not a {what}")
    unique(owner, name, map(key, entries), f"{what}s named")


def inside(owner: type, where: str, path: str) -> None:
    """Refuse a path that leaves the folder of the plugin ``owner``."""

    if problem := path_problem(path):
        raise refuse(
            owner,
            f"{owner.__name__}.{where}: {path!r} {problem}.",
            problem=PluginProblem.plugin_path_outside,
            fix="Write it from the plugin's folder.",
        )


# --------------------------------------------------------------------------- #
# declaring
# --------------------------------------------------------------------------- #


def merged(owner: type, name: str, key: Callable[[Any], str]) -> list[Any]:
    """The entries of ``name`` along the class chain; one with the key of a parent's is in
    its place."""

    found: dict[str, Any] = {}
    for _klass, entries in declared(owner, name):
        found |= {key(entry): entry for entry in entries}
    return list(found.values())


def folder(owner: type) -> Path:
    """The folder of the plugin ``owner``: the one of the file its class is in."""

    file = getattr(owner, "__definition_place__", Place()).file
    return Path(file).parent if file else Path.cwd()


def at(owner: type, place: Place) -> dict[str, Any]:
    """``file`` and ``line`` of a part, from the plugin's folder; empty when it is elsewhere,
    and for an agent, whose parts are in no plugin's folder."""

    if (
        owner_of(owner) is Owner.agent
        or not place.file
        or not Path(place.file).is_relative_to(folder(owner))
    ):
        return {}
    return {
        "file": Path(place.file).relative_to(folder(owner)).as_posix(),
        "line": place.line,
    }


def function_at(owner: type, function: Callable[..., Any]) -> dict[str, Any]:
    """Where a part's function is, and its name there."""

    where = at(owner, place_of(function))
    return {**where, "attr": function.__name__} if where else {}


def class_at(owner: type, cls: type) -> dict[str, Any]:
    """Where a part's class is, and its name there."""

    try:
        file = str(Path(inspect.getfile(cls)).absolute())
    except (OSError, TypeError):
        return {}
    where = at(owner, Place(file, getattr(cls, "__firstlineno__", 0)))
    return {**where, "attr": cls.__name__} if where else {}


def counted(entries: Iterable[Any], what: str) -> str:
    """``2 tabs``, or nothing for none."""

    count = len(list(entries))
    return f"{count} {what}{'s' if count != 1 else ''}" if count else ""
