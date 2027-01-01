"""``npx``: prepare its package without starting it, and find the program it would run.

``npx pkg`` puts a package and what it needs in a folder of its own cache and runs the package's
command there with Node. CLIO has it do the first part with a command that only prints the ``PATH``
it gives a program, which names that folder, and reads the package's own ``package.json`` for the
second (:mod:`clio_agent.tools.prepared_launch`).
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

__all__ = ["npx_program", "npx_warm_argv", "packages_folder"]

#: What is run in the package's place: Node prints the ``PATH`` it was given. It has no character a
#: command shell reads, since ``npx`` starts it through one.
_SHOW_PATH = ("node", "-p", "process.env.PATH")
_YES = frozenset({"-y", "--yes", "-q", "--quiet"})
_PACKAGE = frozenset({"-p", "--package"})


def _parts(command: str, args: Sequence[str]) -> tuple[list[str], list[str]] | None:
    """``(packages, the command line)`` of an ``npx`` declaration. Without ``--package`` the
    command line begins with the package. ``None`` for another launcher, or with an option this
    module does not know."""
    from clio_agent.tools.launcher_cache_lock import _launcher_name  # noqa: PLC0415

    if _launcher_name(command) != "npx":
        return None
    packages: list[str] = []
    rest = [str(arg) for arg in args]
    while rest and rest[0].startswith("-"):
        flag, _, value = rest.pop(0).partition("=")
        if flag == "--":
            break
        if flag in _PACKAGE and (value or rest):
            packages.append(value or rest.pop(0))
        elif flag not in _YES or value:
            return None
    return (packages, rest) if rest else None


def _node(npx: Path) -> Path | None:
    """The Node that runs ``npx``: the one beside it, else the one on ``PATH``."""
    beside = npx.with_name("node.exe" if os.name == "nt" else "node")
    found = str(beside) if beside.is_file() else shutil.which("node")
    return Path(found) if found else None


def npx_warm_argv(command: str, args: Sequence[str], resolved: str) -> tuple[str, ...] | None:
    """The argv that prepares an ``npx`` server's package without starting it.

    It runs ``npx``'s own script with Node, and not ``npx.cmd``, whose shell would read the
    arguments again. ``None`` where the declaration or the installed ``npx`` is not understood.
    """
    parts = _parts(command, args)
    npx = Path(resolved)
    places = (npx.parent / "node_modules" / "npm" / "bin", npx.resolve().parent)
    script = next((p / "npx-cli.js" for p in places if (p / "npx-cli.js").is_file()), None)
    if parts is None or script is None or (node := _node(npx)) is None:
        return None
    packages = parts[0] or parts[1][:1]
    return (str(node), str(script), "-y", *(f"--package={p}" for p in packages), "--", *_SHOW_PATH)


def npx_program(
    command: str, args: Sequence[str], resolved: str, answer: str
) -> tuple[Path, tuple[str, ...]] | None:
    """``(the folder of packages, Node with the script and its arguments)`` that ``npx`` would
    run, from the ``PATH`` it printed; ``None`` where that is no script for Node."""
    parts = _parts(command, args)
    if parts is None or (node := _node(Path(resolved))) is None:
        return None
    packages, line = parts
    for entry in answer.split(os.pathsep):
        commands = Path(entry.strip())
        if commands.name != ".bin" or not commands.parent.is_dir():
            continue
        wanted = packages or line[:1]
        for name in _installed(commands.parent, wanted):
            script = _script(commands.parent / name, line[0] if packages else "")
            if script is not None:
                return commands.parent, (str(node), str(script), *line[1:])
    return None


def _installed(modules: Path, wanted: Sequence[str]) -> list[str]:
    """The names of the packages ``wanted`` in the folder ``modules``: what ``npx`` wrote down it
    put there, or else the names as they were asked for."""
    asked = _read(modules.parent / "package.json").get("dependencies")
    plain = [spec[0] + spec[1:].partition("@")[0] for spec in wanted if spec]
    known = [name for name in plain if (modules / name / "package.json").is_file()]
    return known or [*(asked if isinstance(asked, dict) else ())]


def _script(package: Path, command: str) -> Path | None:
    """The script of ``package`` that ``command`` names, as npm finds it: with ``""`` its one
    command, or the one called like the package."""
    about = _read(package / "package.json")
    name = str(about.get("name") or package.name).rpartition("/")[2]
    declared = about.get("bin")
    commands = {name: declared} if isinstance(declared, str) else dict(declared or {})
    if command:
        found = commands.get(command)
    else:
        found = next(iter(commands.values())) if len(set(commands.values())) == 1 else None
        found = found or commands.get(name)
    if not found:
        return None
    script = Path(os.path.normpath(package / str(found)))
    return script if script.is_relative_to(package) and _for_node(script) else None


def _for_node(script: Path) -> bool:
    try:
        with script.open("rb") as stream:
            first = stream.readline(200)
    except OSError:
        return False
    return b"node" in first if first.startswith(b"#!") else script.suffix in (".js", ".cjs", ".mjs")


def _read(file: Path) -> dict[str, Any]:
    try:
        found = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def packages_folder(script: Path) -> Path | None:
    """The ``node_modules`` folder ``script`` is in, the outermost: what it loads is there."""
    parts = script.parts
    return Path(*parts[: parts.index("node_modules") + 1]) if "node_modules" in parts else None
