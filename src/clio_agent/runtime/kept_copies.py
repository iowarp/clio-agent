"""Copies of files of the person's that are replaced while a fenced program still reads them.

A Kerberos ticket lives for hours and is renewed by putting a new file in its place, and so is a
network's list of certificate authorities. On Linux a fence lets a running program read what was
there when it started, and a folder whole: a new file beside the person's sign-ins is closed to it
(:mod:`.sandbox_linux_reads`). So it reads a copy in a folder of its own, which CLIO writes again
whenever the person's file changes, and removes with it:

* :func:`copy_for`: the ticket, for a plugin's server that is given one
  (``${CLIO_KERBEROS_TICKET}``), in the secret store (:mod:`.clear_secrets`). A cache that is a
  folder, a service's or the kernel's needs no copy: it is given as it is.
* :func:`certificates`: the files that name authorities, where they lie beside sign-ins.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path

from clio_agent.runtime.clear_secrets import plugin_folder, private_folder, ticket_folder
from clio_agent.runtime.sign_ins import KERNEL_KEYS, kerberos_tickets

logger = logging.getLogger(__name__)

__all__ = ["certificates", "copy_for", "refresh"]

#: Folders beside which everything is, and whose own files are never renewed this way.
_SHARED = (Path("/"), Path("/proc"), Path("/run"), Path("/tmp"))  # noqa: S108
#: How often the person's files are looked at, in seconds.
_EVERY_S = 1.0
type _Seen = tuple[int, int, int]
#: By copy: the person's file, and what it was when it was copied last; ``None``: not there.
_COPIES: dict[Path, tuple[Path, _Seen | None]] = {}
#: Held to look at the table alone; ``_COPYING`` while the person's files are read, which a slow
#: disk or network folder can make long. Only who needs a copy that was never made waits for that.
_LOCK, _COPYING = threading.Lock(), threading.Lock()
_WATCHING: threading.Thread | None = None


def copy_for(plugin: str) -> Path | None:
    """The copy of the person's ticket for the servers of ``plugin``, kept current from now on.

    Returns:
        Its path, in a folder that holds nothing else; ``None`` where the ticket is not one file.
    """
    place = next(iter(kerberos_tickets()), None)
    if not sys.platform.startswith("linux") or place is None or place == KERNEL_KEYS:
        return None
    if place.is_dir() or place.is_socket() or _is_folder_cache():
        return None
    private_folder(plugin_folder(plugin))
    return _keep(place, private_folder(ticket_folder(plugin)) / "ticket")


def _keep(place: Path, copy: Path) -> Path:
    """``copy``, which is what ``place`` is from now on."""
    global _WATCHING  # noqa: PLW0603 - one for the process
    with _LOCK:
        new = (_COPIES.get(copy) or (None,))[0] != place
        if new:
            _COPIES[copy] = (place, None)
            copy.unlink(missing_ok=True)
        if _WATCHING is None:
            _WATCHING = threading.Thread(target=_watch, name="kept-copies", daemon=True)
            _WATCHING.start()
    if new:
        refresh()
    return copy


def certificates() -> dict[str, str]:
    """The variables that name a certificate file which lies beside the person's sign-ins or among them, each
    with the copy a fenced program reads in its place.

    The copies are where no program writes: one that could would choose whom the others trust.
    """
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.runtime.sign_ins import certificate_variables, sign_ins  # noqa: PLC0415

    if not sys.platform.startswith("linux"):
        return {}
    closed = {one.path for one in sign_ins()}
    beside = {folder for path in closed for folder in path.parents} - set(_SHARED)
    found: dict[str, str] = {}
    for variable, named in certificate_variables().items():
        place = Path(named).expanduser()
        around = place.resolve().parents
        if place.is_file() and (around[0] in beside or closed.intersection(around)):
            folder = paths.user_data_dir() / "certificates"
            folder.mkdir(parents=True, exist_ok=True)
            name = hashlib.sha256(str(place).encode()).hexdigest()[:16]
            found[variable] = str(_keep(place, folder / f"{name}.pem"))
    return found


def _is_folder_cache() -> bool:
    from clio_agent.runtime.sign_ins import KERBEROS_VARIABLE  # noqa: PLC0415

    return os.environ.get(KERBEROS_VARIABLE, "").strip().upper().startswith("DIR:")


def _watch() -> None:
    pause = threading.Event()
    while not pause.wait(_EVERY_S):
        refresh()


def refresh() -> None:
    """Bring every copy to what the person's ticket is now."""
    with _COPYING:
        with _LOCK:
            known = list(_COPIES.items())
        for copy, (place, seen) in known:
            now = _seen(place)
            if now == seen and (now is None or copy.exists()):
                continue
            try:
                if now is None:
                    copy.unlink(missing_ok=True)
                elif not _copy(place, copy, now):
                    continue  # it is being written: the next look has it whole
            except OSError as exc:
                logger.warning(
                    "reason=kept_copy_not_written path=%s error=%s", place, type(exc).__name__
                )
                continue
            with _LOCK:
                if _COPIES[copy][0] == place:  # else it is to be a copy of another by now
                    _COPIES[copy] = (place, now)


def _seen(path: Path) -> _Seen | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _copy(place: Path, copy: Path, now: _Seen) -> bool:
    """Put ``place`` in ``copy`` in one step, for the owner alone; whether it was whole."""
    content = place.read_bytes()
    if _seen(place) != now:
        return False
    handle, partial = tempfile.mkstemp(dir=copy.parent, prefix=".copy-")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(content)
        os.replace(partial, copy)
    except OSError:
        Path(partial).unlink(missing_ok=True)
        raise
    return True
