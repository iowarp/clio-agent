"""The Kerberos ticket a plugin's server signs in with, kept current in a folder of its own.

A ticket lives for hours and is renewed by putting a new file in its place. On Linux a fence lets
a running program read what was there when it started, and a folder whole: a new file beside the
person's other sign-ins is closed to it. So a server that is given a ticket kept in a file
(``${CLIO_KERBEROS_TICKET}``) reads a copy, in a folder of its plugin's in the secret store
(:mod:`clio_agent.runtime.clear_secrets`), which CLIO writes again whenever the person's changes.
A ticket that is gone (``kdestroy``) takes the copy with it.

A cache that is a folder, a service's or the kernel's needs no copy: it is given as it is.
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
from pathlib import Path

from clio_agent.runtime.clear_secrets import plugin_folder, private_folder, ticket_folder
from clio_agent.runtime.sign_ins import KERNEL_KEYS, kerberos_tickets

logger = logging.getLogger(__name__)

__all__ = ["copy_for", "refresh"]

#: How often the person's ticket is looked at, in seconds.
_EVERY_S = 1.0
type _Seen = tuple[int, int, int]
#: By copy: the person's ticket, and what it was when it was copied last; ``None``: not there.
_COPIES: dict[Path, tuple[Path, _Seen | None]] = {}
_LOCK = threading.Lock()
_WATCHING: threading.Thread | None = None


def copy_for(plugin: str) -> Path | None:
    """The copy of the person's ticket for the servers of ``plugin``, kept current from now on.

    Returns:
        Its path, in a folder that holds nothing else; ``None`` where the ticket is not one file.
    """
    global _WATCHING  # noqa: PLW0603 - one for the process
    place = next(iter(kerberos_tickets()), None)
    if not sys.platform.startswith("linux") or place is None or place == KERNEL_KEYS:
        return None
    if place.is_dir() or place.is_socket() or _is_folder_cache():
        return None
    private_folder(plugin_folder(plugin))
    copy = private_folder(ticket_folder(plugin)) / "ticket"
    with _LOCK:
        if (_COPIES.get(copy) or (None,))[0] != place:
            _COPIES[copy] = (place, None)
            copy.unlink(missing_ok=True)
        if _WATCHING is None:
            _WATCHING = threading.Thread(target=_watch, name="kerberos-ticket", daemon=True)
            _WATCHING.start()
    refresh()
    return copy


def _is_folder_cache() -> bool:
    from clio_agent.runtime.sign_ins import KERBEROS_VARIABLE  # noqa: PLC0415

    return os.environ.get(KERBEROS_VARIABLE, "").strip().upper().startswith("DIR:")


def _watch() -> None:
    pause = threading.Event()
    while not pause.wait(_EVERY_S):
        refresh()


def refresh() -> None:
    """Bring every copy to what the person's ticket is now."""
    with _LOCK:
        for copy, (place, seen) in list(_COPIES.items()):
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
                    "reason=kerberos_ticket_not_copied path=%s error=%s", place, type(exc).__name__
                )
                continue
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
    handle, partial = tempfile.mkstemp(dir=copy.parent, prefix=".ticket-")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(content)
        os.replace(partial, copy)
    except OSError:
        Path(partial).unlink(missing_ok=True)
        raise
    return True
