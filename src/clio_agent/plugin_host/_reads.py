"""What a data function read through its host, so that a page following it hears of a change.

Every method a data function may call changes nothing, so what it gave can be asked for again.
:class:`Reads` keeps each question and a digest of its answer; :func:`another_now` asks them again
and says whether one has another answer. Two are not asked again in full: the open file goes by
its version, since it may hold terabytes, and an artifact's content by the version a reference
names. What a host of the network answered is not followed: only the host can say that it
changed.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from clio.host import Capability, HostError
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host import _wire

if TYPE_CHECKING:
    from clio_agent.plugin_host._host import ServerHost
    from clio_agent.plugin_host._scope import OpenedFile

__all__ = ["Read", "Reads", "another_now"]


@dataclass(frozen=True)
class Read:
    """One thing the function read: what it asked, and what the answer was."""

    capability: Capability
    #: The method, or the name of a value of ``host.session``.
    name: str
    args: tuple[Any, ...] = ()
    kwargs: Mapping[str, Any] = field(default_factory=dict)
    answer: str = ""


class Reads:
    """What one run of a data function read, each question once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, Read] = {}

    def all(self) -> tuple[Read, ...]:
        """What was read so far."""
        with self._lock:
            return tuple(self._rows.values())

    def _keep(self, read: Read) -> None:
        with self._lock:
            # The first answer: when the second was another, the function read a change.
            self._rows.setdefault(
                _digest([read.capability, read.name, read.args, read.kwargs]), read
            )

    def noted(self, capability: Capability, name: str, found: Any, file: OpenedFile | None) -> Any:
        """``found``, a method or a value of the capability, keeping what it gives."""
        if capability is Capability.web:
            return found
        if not inspect.iscoroutinefunction(found):
            if not callable(found):
                self._keep(Read(capability, name, answer=_digest(found)))
            return found
        if capability is Capability.file:

            async def of_file(*args: Any, **kwargs: Any) -> Any:
                version = await run_off_loop(_file_version, file)
                self._keep(Read(capability, "version", answer=version))
                return await found(*args, **kwargs)

            return of_file

        async def asked(*args: Any, **kwargs: Any) -> Any:
            row = _Asked(capability, name, args, kwargs)
            try:
                value = await found(*args, **kwargs)
            except HostError as exc:
                self._keep(row.answered(exc))
                raise
            if row.by_content:
                self._keep(row.answered(value))
            else:
                self._keep(await row.of_version(found.__self__))
            return value

        return asked


@dataclass(frozen=True)
class _Asked:
    """A question to the host, before its answer."""

    capability: Capability
    name: str
    args: tuple[Any, ...]
    kwargs: Mapping[str, Any]

    @property
    def by_content(self) -> bool:
        """Its answer is what is compared; of an artifact's content it is the version."""
        return (self.capability, self.name) != (Capability.artifacts, "read")

    def answered(self, value: Any) -> Read:
        return Read(self.capability, self.name, self.args, self.kwargs, _digest(value))

    async def of_version(self, artifacts: Any) -> Read:
        found = await artifacts.get(*self.args, **self.kwargs)
        return Read(self.capability, "get", self.args, self.kwargs, _digest(found))


def _digest(value: Any) -> str:
    if isinstance(value, HostError):
        value = {"error": str(value.reason), "message": str(value)}
    text = json.dumps(_wire.to_data(value), default=_plain, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def _plain(value: Any) -> str:
    if isinstance(value, bytes):
        return hashlib.sha256(value).hexdigest()
    return str(value)


def _file_version(file: OpenedFile | None) -> str:
    rows = []
    for name, path in (file.files if file is not None else {}).items():
        try:
            facts = path.stat()
            rows.append((name, facts.st_mtime_ns, facts.st_size))
        except OSError:
            rows.append((name, 0, -1))
    return _digest(rows)


async def another_now(make: Callable[[], ServerHost], reads: tuple[Read, ...]) -> bool:
    """Whether one of ``reads`` has another answer now.

    Args:
        make: Makes a host like the one they were read with. It reads stores.
        reads: What was read.
    """
    if not reads:
        return False
    host = await run_off_loop(make)
    for read in reads:
        if read.capability is Capability.file:
            now = await run_off_loop(_file_version, host.scope.file)
        else:
            now = await _again(host, read)
        if now != read.answer:
            return True
    return False


async def _again(host: ServerHost, read: Read) -> str:
    try:
        found = getattr(host.use(read.capability), read.name)
        return _digest(await found(*read.args, **read.kwargs) if callable(found) else found)
    except HostError as exc:
        return _digest(exc)
