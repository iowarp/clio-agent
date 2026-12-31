"""``host.file``: the file a viewer has open and its companions, for a data function."""

from __future__ import annotations

import asyncio
import mimetypes
import threading
from pathlib import Path

from clio.host import FileInfo, HostError, HostReason
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host._scope import HostScope

#: One read is one message to the plugin's process.
MAX_READ = 64 * 1024 * 1024


class HostFile:
    """:class:`clio.host.OpenFile` over :class:`~clio_agent.plugin_host.OpenedFile`."""

    def __init__(self, scope: HostScope) -> None:
        self._scope, self._opened = scope, scope.file

    def _named(self, name: str = "") -> tuple[str, Path]:
        if self._opened is None or not self._opened.files:
            raise HostError(HostReason.file_unavailable, "no file is open")
        files = self._opened.files
        wanted = name or next(iter(files))
        if wanted not in files:
            raise HostError(HostReason.file_unavailable, f"{name!r} is no companion of the file")
        return wanted, files[wanted]

    def _info(self, name: str) -> FileInfo:
        wanted, path = self._named(name)
        opened = self._opened.media_type if self._opened is not None and not name else ""
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise HostError(HostReason.file_unavailable, f"{wanted} cannot be read: {exc}") from exc
        return FileInfo(wanted, size, opened or mimetypes.guess_type(wanted)[0] or "")

    async def info(self) -> FileInfo:
        """:meth:`clio.host.OpenFile.info`."""

        return await run_off_loop(self._info, "")

    async def companions(self) -> tuple[FileInfo, ...]:
        """:meth:`clio.host.OpenFile.companions`."""

        opened, _ = self._named()
        names = [name for name in (self._opened.files if self._opened else ()) if name != opened]
        return await run_off_loop(lambda: tuple(self._info(name) for name in names))

    async def read(self, start: int = 0, length: int | None = None, *, name: str = "") -> bytes:
        """:meth:`clio.host.OpenFile.read`."""

        if start < 0 or (length is not None and length < 0):
            raise HostError(HostReason.invalid, "start and length are 0 or more")
        wanted, path = self._named(name)

        def read() -> bytes:
            try:
                wants = path.stat().st_size - start if length is None else length
                if wants > MAX_READ:
                    raise HostError(
                        HostReason.too_large,
                        f"{wants} bytes of {wanted} are more than the {MAX_READ} of one read. "
                        "Read it in parts with start and length, or open host.file.path() with "
                        "a library that reads parts itself",
                    )
                with path.open("rb") as stream:
                    stream.seek(start)
                    return stream.read(-1 if length is None else length)
            except OSError as exc:
                raise HostError(
                    HostReason.file_unavailable, f"{wanted} cannot be read: {exc}"
                ) from exc

        return await run_off_loop(read)

    async def path(self, name: str = "") -> Path:
        """:meth:`clio.host.OpenFile.path`."""

        return self._named(name)[1]

    async def linked(self, target: str, *, beside: Path | None = None, ask: bool = True) -> Path:
        """:meth:`clio.host.OpenFile.linked`."""

        from clio_agent.plugin_host.linked import linked_file  # noqa: PLC0415

        withdrawn = threading.Event()
        holder = None if beside is None else Path(beside)
        try:
            return await run_off_loop(linked_file, self._scope, target, holder, ask, withdrawn)
        except asyncio.CancelledError:
            withdrawn.set()
            raise


__all__ = ["HostFile"]
