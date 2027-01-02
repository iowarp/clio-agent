"""The files a command left in a format CLIO only reads, which no write policy sees.

A script saves where it likes, and the command that ran it does not name the file. So once such a
call has ended, every folder of the workspace is looked at for a file with an old extension that was
changed since the call began, however many files there are. A folder is listed again only when its
own time says that something was made, renamed or removed in it; otherwise a look asks for that time
and for the times of the old files in it. A copy of an old file that is there is no new document and
is left out.

A look that is not through after :data:`TIME_LIMIT_S` says so, and the next one still goes back to
when the first call began. A command that went on in the background is looked for the same way until
it has ended, so what it made is told with the next call's result after that.
"""

from __future__ import annotations

import os
import time
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from clio_agent.gact.artifacts.cas import sha256_file
from clio_agent.runtime.old_formats import is_old_format

__all__ = ["PARTLY_CHECKED", "OldFormatLook"]

#: Typed note: the workspace could not be looked through in time; a later call goes on with it.
PARTLY_CHECKED = "old_formats_partly_checked"
#: The seconds one look may hold a call's result. A first look at 100,000 files on a local disk
#: takes a fraction of one; a slow network drive may take several looks.
TIME_LIMIT_S = 3.0
#: Git's own, CLIO's scratch, and packages: nothing in them is a document of this work.
_SKIPPED = frozenset({".git", ".tmp", "node_modules", "__pycache__"})
#: A file is stamped by a clock that runs a few milliseconds behind the one a call is timed by.
_SLACK_S = 0.05
#: A folder that changed less than this before it was listed may change again within one tick of
#: its clock, so its list is not kept.
_SETTLED_S = 2.0


@dataclass
class _Folder:
    time_ns: int
    folders: list[str]
    old_files: list[str]


@dataclass
class OldFormatLook:
    """What one session knows of its workspace's folders, and since when it has to look."""

    #: The start of the earliest call whose files are not all known yet.
    since: float | None = None
    _folders: dict[str, _Folder] = field(default_factory=dict)
    #: The files that were told, each with the time it had.
    _told: dict[str, int] = field(default_factory=dict)
    _noted: dict[str, int] = field(default_factory=dict)

    def made(
        self, root: Path, since: float | None, *, running: bool, telling: bool = True
    ) -> tuple[list[Path], bool]:
        """The old-format files written since ``since``, or since the earliest call still open.

        Args:
            root: The workspace's folder.
            since: When the call began, in seconds since the epoch; nothing at the end of a turn.
            running: A command of the session still runs in the background, so a later look goes
                back as far as this one.
            telling: The agent reads the answer. Without that, the next look has the files too.

        Returns:
            The files not returned before, and whether every folder was looked at.
        """
        start = min(filter(None, (self.since, since)), default=None)
        if start is None:
            return [], True
        until = time.monotonic() + TIME_LIMIT_S
        there: list[tuple[str, os.stat_result]] = []
        complete = True
        for folder in self._walk(str(root)):
            if time.monotonic() > until:
                complete = False
                break
            for path in folder.old_files:
                try:
                    there.append((path, os.stat(path, follow_symlinks=False)))
                except OSError:
                    continue  # it went while the folders were looked at
        said = self._told if telling else self._noted
        found = []
        for path, stat in there:
            if stat.st_mtime < start - _SLACK_S or said.get(path) == stat.st_mtime_ns:
                continue
            said[path] = stat.st_mtime_ns
            if not _is_copy(path, stat, there, start):
                found.append(Path(path))
        self.since = start if running or not complete or not telling else None
        return found, complete

    def _walk(self, root: str) -> Iterator[_Folder]:
        waiting = deque([root])
        while waiting:
            path = waiting.popleft()
            try:
                folder = self._listed(path)
            except OSError:  # gone since, or closed to this account
                self._folders.pop(path, None)
                continue
            waiting.extend(folder.folders)
            yield folder

    def _listed(self, path: str) -> _Folder:
        changed = os.stat(path).st_mtime_ns
        kept = self._folders.get(path)
        if kept is not None and kept.time_ns == changed:
            return kept
        folder = _Folder(changed, [], [])
        with os.scandir(path) as entries:
            for entry in entries:
                if is_old_format(entry.name):
                    if entry.is_file(follow_symlinks=False):
                        folder.old_files.append(entry.path)
                elif entry.name not in _SKIPPED and entry.is_dir(follow_symlinks=False):
                    folder.folders.append(entry.path)
        if time.time() - changed / 1e9 > _SETTLED_S:
            self._folders[path] = folder
        else:
            self._folders.pop(path, None)
        return folder


def _is_copy(
    path: str, stat: os.stat_result, there: list[tuple[str, os.stat_result]], start: float
) -> bool:
    """Whether a file that was there before the call has the same bytes."""
    try:
        return any(
            other.st_size == stat.st_size
            and other.st_mtime < start - _SLACK_S
            and sha256_file(Path(earlier)) == sha256_file(Path(path))
            for earlier, other in there
        )
    except OSError:
        return False
