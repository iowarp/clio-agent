"""Lets Python's own library work in a Windows AppContainer (stdlib only).

Python finds this by itself where CLIO's launcher put this folder on ``PYTHONPATH``
(:mod:`clio_agent.runtime.windows_container_launch`); a plugin's worker, which reads no
``PYTHONPATH``, runs it first. Three things of the library do not fit a container:

* It names its pipes outside ``\\\\.\\pipe\\LOCAL\\``, where a container may make none, so no
  ``asyncio`` child and no ``multiprocessing`` starts.
* A folder made with mode ``0o700`` is opened to the account alone and not to the container, so
  a program could not use its own ``tempfile.mkdtemp()``. It gets the list of the folder it is
  in, which is the plugin's own.
* Windows keeps a container from ``NUL``. ``subprocess.DEVNULL`` is an empty file of its own for
  each child, and ``os.devnull`` names a file of this process: it can be written and read, but
  what was written to it stays there until the process ends.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import sys
import tempfile
import uuid
from typing import Any

_PIPES, _LOCAL = "\\\\.\\pipe\\", "\\\\.\\pipe\\LOCAL\\"


def local_pipe(name: str) -> str:
    """``name`` where a container may make a pipe; anything else as it is."""
    if name.startswith(_PIPES) and not name.startswith(_LOCAL):
        return _LOCAL + name.removeprefix(_PIPES)
    return name


def _pipes() -> None:
    import _winapi  # noqa: PLC0415 - Windows only

    for function in ("CreateNamedPipe", "CreateFile", "WaitNamedPipe"):
        made: Any = getattr(_winapi, function)

        def renamed(name: str, *rest: Any, _made: Any = made) -> Any:
            return _made(local_pipe(name), *rest)

        setattr(_winapi, function, renamed)


def _folders() -> None:
    made = os.mkdir

    def mkdir(path: Any, mode: int = 0o777, **rest: Any) -> None:
        made(path, 0o777 if mode == 0o700 else mode, **rest)

    os.mkdir = mkdir


def _null_device() -> None:
    with contextlib.suppress(OSError):
        os.close(os.open(os.devnull, os.O_RDWR))
        return  # a later Windows lets a container open it
    import subprocess  # noqa: PLC0415 - only where it is needed

    folder = tempfile.gettempdir()
    nothing = os.path.join(folder, f"clio-nul-{uuid.uuid4().hex}")
    os.close(os.open(nothing, os.O_RDWR | os.O_CREAT | os.O_EXCL))

    def removed() -> None:
        with contextlib.suppress(OSError):
            os.remove(nothing)

    atexit.register(removed)
    os.devnull = nothing

    def own_nothing(self: Any) -> int:
        if not hasattr(self, "_devnull"):
            name = os.path.join(folder, f"clio-nul-{uuid.uuid4().hex}")
            gone = getattr(os, "O_TEMPORARY", 0)  # once the last of those who have it ends
            self._devnull = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | gone)
        return int(self._devnull)

    subprocess.Popen._get_devnull = own_nothing  # type: ignore[attr-defined]


if sys.platform == "win32" and os.environ.get("CLIO_CONTAINER"):
    _pipes()
    _folders()
    _null_device()
