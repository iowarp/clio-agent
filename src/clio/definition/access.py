"""What a plugin's code reaches and needs: ``network``, ``capabilities``, ``requirements``,
``npm_requirements``, ``runtimes`` and ``catalogs``. A person sees each before the plugin runs."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

from clio._npm import parse_npm
from clio.definition import PLUGIN, declared, refuse
from clio.definition._lists import a_list, inside, unique
from clio.host import Capability
from clio.names import named
from clio.runtime import Runtime
from clio.sign_in import HOST

ATTRIBUTES = {
    "network": 'the hosts its code and pages reach: `["api.example.org"]`',
    "capabilities": "what its code uses of `PluginHost` (`Capability`)",
    "requirements": 'the Python packages it needs: `["pymatgen>=2026.1"]`',
    "npm_requirements": (
        'the npm packages its pages and Node.js programs import: `["katex@0.16.11"]`'
    ),
    "runtimes": "the programs its tools run on, which CLIO installs (`Runtime`)",
    "catalogs": "folders with A2UI catalogs",
}
APPLIES_TO = PLUGIN
_NAMES: dict[str, type[StrEnum]] = {"capabilities": Capability, "runtimes": Runtime}
_PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\s*(\[[^\]]*\])?\s*([(<>=!~;].*)?")


def check(owner: type, name: str, value: Any) -> None:
    """Names for what has a fixed set of them, and text for the rest, none of it twice."""

    where = f"{owner.__name__}.{name}"
    words = _NAMES.get(name)
    entries = a_list(owner, name, value, f"{words.__name__} names" if words else "text")
    if words is not None:
        for entry in entries:
            try:
                named(where, entry, words)
            except TypeError as exc:
                raise refuse(owner, str(exc)) from exc
    else:
        for entry in entries:
            if not isinstance(entry, str) or not entry.strip():
                raise refuse(owner, f"{where} holds {entry!r}, which is not text")
            _TEXTS[name](owner, name, entry)
    if name == "npm_requirements":
        entries = [parse_npm(entry).name for entry in entries]  # one version of each
    unique(owner, name, (str(entry).lower() for entry in entries), "entries for")


def _host(owner: type, name: str, host: str) -> None:
    if not HOST.fullmatch(host):
        raise refuse(
            owner,
            f"{owner.__name__}.{name}: {host!r} is not a host name.",
            fix="Write the exact name of a computer, such as api.example.org, with no https://, "
            "path or *. A service on this computer has its port: localhost:8888.",
        )


def _requirement(owner: type, name: str, text: str) -> None:
    if not _PACKAGE.fullmatch(text.strip()):
        raise refuse(
            owner,
            f"{owner.__name__}.{name}: {text!r} is not a package of the Python index.",
            fix="Write its name and version, such as pymatgen>=2026.1.",
        )


def _npm_requirement(owner: type, name: str, text: str) -> None:
    try:
        parse_npm(text)
    except ValueError as exc:
        raise refuse(
            owner,
            f"{owner.__name__}.{name}: {text!r} {exc}.",
            fix="Write its name and the exact version, such as katex@0.16.11 or "
            "@codemirror/view@6.34.1.",
        ) from exc


_TEXTS = {
    "network": _host,
    "requirements": _requirement,
    "npm_requirements": _npm_requirement,
    "catalogs": inside,
}


def declare(owner: type, name: str) -> dict[str, Any]:
    """The values of the class chain, each once."""

    found = [str(entry) for _klass, entries in declared(owner, name) for entry in entries]
    if name == "network":
        found = [host.lower() for host in found]
    elif name in ("requirements", "npm_requirements"):
        found = [text.strip() for text in found]
    return {name: list(dict.fromkeys(found))}
