"""What a program on a Mac needs beside its own files when it reads only what is listed.

Root cause, from Seatbelt's own denials (2027-01-02, macOS 26, Codex 0.179.0), of every start that
ended with ``Operation not permitted``: **to follow a path, Seatbelt asks for ``file-read-metadata``
on each link along it, and that was refused on ``/opt/homebrew/opt/python@3.14`` although the
profile listed that very path, because Codex replaces a listed link by the folder it leads to
before it writes the rule.** So no entry can open a link by itself. Listing one opens its target
instead, which is why links are never listed here.

A link can be passed only where the folder it is *in* is listed (:func:`start_reads`). That is done
for folders that hold nothing but links and programs: Homebrew's ``opt``, ``uv``'s folder of
Pythons. Anywhere else the folder may hold a person's files. A program behind such a link is then
refused with the reason (:class:`BehindALinkError`), which the system's own error does not give.

Node.js asks for more than it needs: the computer's OpenSSL settings, without which it ends, and
each folder above a module, to follow links (:func:`node_settings`, :func:`by_its_file`).
"""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Iterator, Sequence
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = ["BehindALinkError", "by_its_file", "node_settings", "start_reads"]

#: As many links as the system follows before it gives up.
_MOST_LINKS = 40
#: The parts of Homebrew's own settings its libraries read as they start. Others can hold secrets.
_HOMEBREW_SETTINGS = ("etc/openssl@3", "etc/ca-certificates")
_NODE_AS_NAMED = ("--preserve-symlinks", "--preserve-symlinks-main")


class BehindALinkError(ValueError):
    """A program cannot start: the way to it leads through a link the child may not read."""


def _links_to(path: str) -> Iterator[Path]:
    """Each link on the way to ``path``, where the link itself is.

    One directly under ``/`` (``/tmp``, ``/var``) is left out: Codex's profile lets a child pass
    those of the system.
    """
    ahead = list(reversed(Path(path).parts[1:]))
    here, followed = Path("/"), 0
    while ahead and followed < _MOST_LINKS:
        part = ahead.pop()
        here = here.parent if part == ".." else here / part
        try:
            target = here.readlink() if here.is_symlink() else None
        except OSError:
            return
        if target is None:
            continue
        followed += 1
        if here.parent != Path("/"):
            yield here
        ahead.extend(reversed([name for name in target.parts if name != "/"]))
        here = Path("/") if target.is_absolute() else here.parent


def _homebrew(path: str) -> list[Path]:
    """Homebrew's programs when ``path`` is one of them: they load libraries from each other."""
    parts = Path(path).resolve().parts
    if "Cellar" not in parts:
        return []
    prefix = Path(*parts[: parts.index("Cellar")])
    if not (prefix / "opt").is_dir():
        return []
    return [prefix / name for name in ("Cellar", "opt", *_HOMEBREW_SETTINGS)]


def _only_programs(folder: Path) -> bool:
    """Whether everything a folder shows is a link, or a folder with programs in ``bin``."""
    try:
        with os.scandir(folder) as entries:
            return all(
                entry.is_symlink()
                or (entry.name.startswith(".") and not entry.is_dir(follow_symlinks=False))
                or (entry.is_dir() and (Path(entry.path) / "bin").is_dir())
                or entry.name == ".temp"  # of uv's
                for entry in entries
            )
    except OSError:
        return False


def start_reads(roots: Sequence[str], command: Sequence[str]) -> tuple[str, ...]:
    """The folders to list beside ``roots`` so that ``command`` can start.

    Args:
        roots: What is listed for the child already.
        command: The program and its arguments, with what starts it. An argument that is no
            program is not opened, and refuses nothing.

    Raises:
        BehindALinkError: A program is behind a link in a folder that holds other files too.
    """
    named = [part for part in command if part.startswith("/") and os.path.exists(part)]
    programs = [part for part in named if os.path.isfile(part) and os.access(part, os.X_OK)]
    found: dict[Path, None] = {}
    for path in (*programs, *roots):
        found.update(dict.fromkeys(f for f in _homebrew(path) if f.exists()))
    real = [Path(root).resolve() for root in roots]
    for path in dict.fromkeys((*programs, *roots)):
        for link in _links_to(path):
            folder = link.parent
            if any(folder.is_relative_to(root) for root in (*real, *found)):
                continue
            if _only_programs(folder):
                found[folder] = None
            elif path in programs:
                raise BehindALinkError(
                    f"{path} cannot start while programs read only what is listed for them: it is "
                    f"behind the link {link}, and macOS lets a program pass a link only when it "
                    f"may read the folder around it. {folder} holds other files, so CLIO does not "
                    f"open it. Use the file itself: {os.path.realpath(path)}"
                )
            else:
                logger.info("reason=macos_link_closed link=%s path=%s", link, path)
    return tuple(map(str, found))


def _is_node(program: str) -> bool:
    return Path(program).name == "node"


def _script(path: str) -> bool:
    try:
        with open(path, "rb") as file:
            return file.read(2) == b"#!"
    except OSError:
        return False


def by_its_file(
    command: str, args: Sequence[str], cwd: Path | str | None = None
) -> tuple[str, list[str]]:
    """``(command, args)`` with a script named by its own file, not by a link to it.

    With :func:`node_settings` Node.js takes a program for where it is named. A package's command in
    ``node_modules/.bin`` is a link, and would look for its modules there.
    """
    found = command if os.path.isabs(command) else shutil.which(command) or command
    if os.path.islink(found) and _script(os.path.realpath(found)):
        return os.path.realpath(found), list(args)
    if _is_node(found):
        at = next((i for i, part in enumerate(args) if not part.startswith("-")), None)
        if at is not None:
            script = os.path.join(cwd or os.getcwd(), args[at])
            if os.path.isfile(script):
                return command, [*args[:at], os.path.realpath(script), *args[at + 1 :]]
    return command, list(args)


def node_settings() -> dict[str, str]:
    """The variables with which Node.js starts where it reads only what is listed.

    It then follows no link of a module's: packages laid out as links into a shared store (pnpm)
    do not find each other, which they would not without these either, since it is refused the
    folders above them.
    """
    options = [os.environ.get("NODE_OPTIONS", ""), *_NODE_AS_NAMED]
    settings = {"NODE_OPTIONS": " ".join(filter(None, options))}
    if not os.environ.get("OPENSSL_CONF"):
        settings["OPENSSL_CONF"] = os.devnull
    return settings
