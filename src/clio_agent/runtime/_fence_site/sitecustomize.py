"""Windows MXC home-state overlay for confined Python children (stdlib only).

Loaded via ``PYTHONPATH`` when ``CLIO_FENCE_HOME_STATE`` is set by
:mod:`clio_agent.runtime.fence_container_env`. ``USERPROFILE`` remains on the real user
profile so ``Path.home()`` and ``~`` read existing configs and sign-ins directly from the
host, while writes to non-excluded dot-folder subpaths under ``~`` land in the granted
per-workspace ``CLIO_FENCE_HOME_STATE`` upper layer without shadowing real host files.
Secret and blocked paths come from ``CLIO_FENCE_HOME_EXCLUDED`` (populated at launch from
:mod:`clio_agent.runtime.read_rules` and :mod:`clio_agent.runtime.report_redaction`).
"""

from __future__ import annotations

import builtins
import errno
import importlib.machinery
import io
import json
import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, AnyStr, Generic

_ACTIVE_ATTR = "_clio_fence_home_state_active"
_WRITE_OPEN_MODES = ("w", "a", "x", "+")
_OS_OPEN_WRITE_MASK = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


def _strip_extended_prefix(path: str) -> str:
    """Strip Windows ``\\\\?\\`` extended-length prefixes for comparison."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


def _is_dotdir_name(name: str) -> bool:
    """Return True if a top-level home entry name is a dotdir name."""
    return name.startswith(".") and name not in {".", ".."}


@dataclass(frozen=True)
class _ResolvedPath:
    """An eligible path under ``REAL_HOME`` mapped onto ``STATE_ROOT``."""

    rel: tuple[str, ...]
    real_target: str
    state_target: str
    is_bytes: bool

    def encode_state(self) -> str | bytes:
        return os.fsencode(self.state_target) if self.is_bytes else self.state_target


class _DirEntryProxy(Generic[AnyStr]):
    """Lightweight ``os.DirEntry`` proxy rewriting ``path`` onto the caller's directory."""

    __slots__ = ("_entry", "_path")

    def __init__(self, entry: os.DirEntry[AnyStr], caller_dir: AnyStr) -> None:
        self._entry: os.DirEntry[AnyStr] = entry
        self._path: AnyStr = os.path.join(caller_dir, entry.name)

    @property
    def name(self) -> AnyStr:
        return self._entry.name

    @property
    def path(self) -> AnyStr:
        return self._path

    def inode(self) -> int:
        return self._entry.inode()

    def is_dir(self, follow_symlinks: bool = True) -> bool:
        return self._entry.is_dir(follow_symlinks=follow_symlinks)

    def is_file(self, follow_symlinks: bool = True) -> bool:
        return self._entry.is_file(follow_symlinks=follow_symlinks)

    def is_symlink(self) -> bool:
        return self._entry.is_symlink()

    def is_junction(self) -> bool:
        return self._entry.is_junction()

    def stat(self, follow_symlinks: bool = True) -> os.stat_result:
        return self._entry.stat(follow_symlinks=follow_symlinks)

    def __fspath__(self) -> AnyStr:
        return self._path

    def __repr__(self) -> str:
        return f"<DirEntry {self.name!r}>"


class _MergedScandirIterator(Generic[AnyStr]):
    """Context-managed ``os.scandir`` iterator merging upper state and lower real entries."""

    __slots__ = (
        "_overlay",
        "_real_dir",
        "_state_it",
        "_real_it",
        "_caller_dir",
        "_only_dotdirs",
        "_seen",
    )

    def __init__(
        self,
        overlay: _HomeStateOverlay,
        real_dir: str,
        state_it: Any,
        real_it: Any | None,
        caller_dir: AnyStr,
        *,
        only_dotdirs: bool = False,
    ) -> None:
        self._overlay = overlay
        self._real_dir = real_dir
        self._state_it: Any | None = state_it
        self._real_it: Any | None = real_it
        self._caller_dir: AnyStr = caller_dir
        self._only_dotdirs = only_dotdirs
        self._seen: set[str] = set()

    def __enter__(self) -> _MergedScandirIterator[AnyStr]:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __iter__(self) -> _MergedScandirIterator[AnyStr]:
        return self

    def __next__(self) -> os.DirEntry[AnyStr] | _DirEntryProxy[AnyStr]:
        while self._state_it is not None:
            try:
                entry: os.DirEntry[AnyStr] = next(self._state_it)
            except StopIteration:
                self._state_it.close()
                self._state_it = None
                break
            decoded = os.fsdecode(entry.name)
            if self._only_dotdirs and not _is_dotdir_name(decoded):
                continue
            if self._overlay.is_excluded_real(os.path.join(self._real_dir, decoded)):
                continue
            self._seen.add(os.path.normcase(decoded))
            return _DirEntryProxy(entry, self._caller_dir)

        while self._real_it is not None:
            try:
                real_entry: os.DirEntry[AnyStr] = next(self._real_it)
            except StopIteration:
                self._real_it.close()
                self._real_it = None
                break
            if os.path.normcase(os.fsdecode(real_entry.name)) in self._seen:
                continue
            return real_entry

        raise StopIteration

    def close(self) -> None:
        state_it = self._state_it
        real_it = self._real_it
        self._state_it = None
        self._real_it = None
        try:
            if state_it is not None:
                state_it.close()
        finally:
            if real_it is not None:
                real_it.close()


class _NonDescriptorCallable:
    """Wrap a Python function so class-body assignment does not bind it as a method.

    CPython <= 3.11 ``pathlib._NormalAccessor`` assigns ``stat = os.stat``,
    ``lstat = os.lstat``, ``open = os.open``, etc. directly on the class. C builtins
    lack ``__get__`` and stay unbound; plain Python functions implement ``__get__``
    and receive ``self`` as an extra positional argument when accessed on an instance.
    """

    __slots__ = ("_fn", "__name__", "__qualname__")

    def __init__(self, fn: Any) -> None:
        self._fn = fn
        self.__name__ = getattr(fn, "__name__", "")
        self.__qualname__ = getattr(fn, "__qualname__", "")

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._fn(*args, **kwargs)


class _HomeStateOverlay:
    """Upper-layer dot-folder overlay backed by ``CLIO_FENCE_HOME_STATE``."""

    def __init__(
        self,
        real_home: str,
        state_root: str,
        excluded: Iterable[str] = (),
    ) -> None:
        self.real_home = os.path.abspath(_strip_extended_prefix(real_home))
        self.state_root = os.path.abspath(_strip_extended_prefix(state_root))
        self._real_home_norm = os.path.normcase(self.real_home).rstrip("\\/")
        self._real_home_prefix = self._real_home_norm + os.sep
        self._state_root_norm = os.path.normcase(self.state_root).rstrip("\\/")
        self._state_root_prefix = self._state_root_norm + os.sep
        excluded_pairs: list[tuple[str, str]] = []
        for item in excluded:
            if not isinstance(item, str) or not item.strip():
                continue
            norm = os.path.normcase(os.path.abspath(_strip_extended_prefix(item))).rstrip("\\/")
            if norm:
                excluded_pairs.append((norm, norm + os.sep))
        self._excluded: tuple[tuple[str, str], ...] = tuple(dict.fromkeys(excluded_pairs))

        # Capture unpatched stdlib primitives once before installing wrappers.
        self._orig_builtins_open = builtins.open
        self._orig_io_open = io.open
        self._orig_os_open = os.open
        self._orig_mkdir = os.mkdir
        self._orig_stat = os.stat
        self._orig_lstat = os.lstat
        self._orig_listdir = os.listdir
        self._orig_scandir = os.scandir
        self._orig_unlink = os.unlink
        self._orig_remove = os.remove
        self._orig_rmdir = os.rmdir
        self._orig_replace = os.replace
        self._orig_rename = os.rename
        self._orig_chmod = os.chmod
        self._orig_exists = os.path.exists
        self._orig_lexists = os.path.lexists
        self._orig_isdir = os.path.isdir
        self._orig_isfile = os.path.isfile
        self._orig_islink = os.path.islink

    def _normalize_input(self, path: Any) -> tuple[str, str, bool] | None:
        """Return ``(clean_abs, norm, is_bytes)`` or ``None`` for fds/non-paths."""
        if isinstance(path, int):
            return None
        try:
            raw = os.fspath(path)
        except TypeError:
            return None
        is_bytes = isinstance(raw, bytes)
        text = os.fsdecode(raw)
        if not text:
            return None
        clean_abs = os.path.abspath(_strip_extended_prefix(text))
        norm = os.path.normcase(clean_abs).rstrip("\\/")
        return clean_abs, norm, is_bytes

    def is_real_home(self, path: Any) -> bool:
        """Return True if ``path`` resolves to ``REAL_HOME`` itself."""
        normalized = self._normalize_input(path)
        if normalized is None:
            return False
        _, norm, _ = normalized
        return norm == self._real_home_norm

    def is_excluded_real(self, real_path: str) -> bool:
        """Return True if ``real_path`` matches or lies inside an excluded secret/blocked root."""
        norm = os.path.normcase(os.path.abspath(_strip_extended_prefix(real_path))).rstrip("\\/")
        return any(
            norm == ex_norm or norm.startswith(ex_prefix) for ex_norm, ex_prefix in self._excluded
        )

    def resolve(self, path: Any) -> _ResolvedPath | None:
        """Resolve an eligible dotdir path under ``REAL_HOME``, else ``None``."""
        normalized = self._normalize_input(path)
        if normalized is None:
            return None
        clean_abs, norm, is_bytes = normalized
        if norm == self._state_root_norm or norm.startswith(self._state_root_prefix):
            return None
        if not norm.startswith(self._real_home_prefix):
            return None
        rel_str = os.path.relpath(clean_abs, self.real_home)
        rel = tuple(part for part in rel_str.split(os.sep) if part)
        if not rel or not _is_dotdir_name(rel[0]):
            return None
        real_target = os.path.join(self.real_home, *rel)
        if self.is_excluded_real(real_target):
            return None
        state_target = os.path.join(self.state_root, *rel)
        return _ResolvedPath(
            rel=rel,
            real_target=real_target,
            state_target=state_target,
            is_bytes=is_bytes,
        )

    def resolve_file(self, path: Any) -> _ResolvedPath | None:
        """Resolve a depth >= 2 path eligible for file operations."""
        resolved = self.resolve(path)
        if resolved is None or len(resolved.rel) < 2:
            return None
        return resolved

    def resolve_query(self, path: Any) -> _ResolvedPath | None:
        """Resolve a path eligible for directory/metadata queries."""
        resolved = self.resolve(path)
        if resolved is None:
            return None
        if len(resolved.rel) == 1 and (
            self._orig_isfile(resolved.real_target) or self._orig_islink(resolved.real_target)
        ):
            return None
        return resolved

    def resolve_dir(self, path: Any) -> _ResolvedPath | None:
        """Resolve a path eligible for directory creation/listing/removal."""
        resolved = self.resolve(path)
        if resolved is None:
            return None
        if self._orig_isfile(resolved.real_target) or self._orig_islink(resolved.real_target):
            return None
        return resolved

    def _safe_getsize(self, target: str) -> int:
        try:
            return self._orig_lstat(target).st_size
        except OSError:
            return -1

    def can_shadow_real_file(self, real_target: str) -> bool:
        """Return True when ``real_target`` does not exist or is a 0-byte advisory ``.lock``."""
        if not self._orig_lexists(real_target):
            return True
        return (
            self._orig_isfile(real_target)
            and not self._orig_islink(real_target)
            and real_target.lower().endswith(".lock")
            and self._safe_getsize(real_target) == 0
        )

    def ensure_dir(self, target: str) -> None:
        """Create ``target`` and missing parents using unpatched ``os.mkdir``."""
        if self._orig_isdir(target):
            return
        parent = os.path.dirname(target)
        if parent and parent != target and not self._orig_isdir(parent):
            self.ensure_dir(parent)
        try:
            self._orig_mkdir(target)
        except FileExistsError:
            if not self._orig_isdir(target):
                raise

    def materialize_parent(self, resolved: _ResolvedPath) -> None:
        """Mirror an existing host parent directory into ``STATE_ROOT`` before writing."""
        real_parent = os.path.dirname(resolved.real_target)
        state_parent = os.path.dirname(resolved.state_target)
        if self._orig_isdir(real_parent) and not self._orig_isdir(state_parent):
            self.ensure_dir(state_parent)

    def _touch_empty_shadow(self, state_target: str) -> None:
        fd = self._orig_os_open(state_target, os.O_CREAT | os.O_WRONLY, 0o666)
        os.close(fd)

    def _wrap_open(self, orig_open: Any) -> Any:
        def wrapped_open(
            file: Any,
            mode: str = "r",
            buffering: int = -1,
            encoding: str | None = None,
            errors: str | None = None,
            newline: str | None = None,
            closefd: bool = True,
            opener: Any = None,
        ) -> Any:
            resolved = self.resolve_file(file)
            if resolved is not None:
                is_write = isinstance(mode, str) and any(ch in mode for ch in _WRITE_OPEN_MODES)
                if is_write:
                    if self._orig_lexists(resolved.state_target) or self.can_shadow_real_file(
                        resolved.real_target
                    ):
                        self.materialize_parent(resolved)
                        if (
                            not self._orig_lexists(resolved.state_target)
                            and self._orig_lexists(resolved.real_target)
                            and "r" in mode
                            and "+" in mode
                        ):
                            self._touch_empty_shadow(resolved.state_target)
                        file = resolved.encode_state()
                elif self._orig_lexists(resolved.state_target):
                    file = resolved.encode_state()
            return orig_open(file, mode, buffering, encoding, errors, newline, closefd, opener)

        return wrapped_open

    def _resolve_dir_listing_pair(self, path: Any) -> tuple[str, str, bool, bool, Any] | None:
        """Return ``(real_dir, state_dir, only_dotdirs, is_bytes, caller_dir)`` or ``None``."""
        if isinstance(path, int):
            return None
        if path is None:
            lookup: Any = "."
            caller_dir: Any = "."
            is_bytes = False
        else:
            try:
                raw = os.fspath(path)
            except TypeError:
                return None
            lookup = raw
            caller_dir = raw
            is_bytes = isinstance(raw, bytes)

        if self.is_real_home(lookup):
            return self.real_home, self.state_root, True, is_bytes, caller_dir
        resolved = self.resolve_dir(lookup)
        if resolved is None:
            return None
        return resolved.real_target, resolved.state_target, False, is_bytes, caller_dir

    def install(self) -> None:
        """Install home-state overlay wrappers onto stdlib filesystem entry points."""
        overlay = self

        builtins.open = _NonDescriptorCallable(overlay._wrap_open(overlay._orig_builtins_open))  # type: ignore[assignment]
        io.open = _NonDescriptorCallable(overlay._wrap_open(overlay._orig_io_open))  # type: ignore[assignment]

        def wrapped_os_open(
            path: Any,
            flags: int,
            mode: int = 0o777,
            *,
            dir_fd: int | None = None,
        ) -> int:
            if dir_fd is None:
                resolved = overlay.resolve_file(path)
                if resolved is not None:
                    is_write = bool(flags & _OS_OPEN_WRITE_MASK)
                    if is_write:
                        if overlay._orig_lexists(
                            resolved.state_target
                        ) or overlay.can_shadow_real_file(resolved.real_target):
                            overlay.materialize_parent(resolved)
                            if (
                                not overlay._orig_lexists(resolved.state_target)
                                and overlay._orig_lexists(resolved.real_target)
                                and not (flags & os.O_CREAT)
                            ):
                                overlay._touch_empty_shadow(resolved.state_target)
                            path = resolved.encode_state()
                    elif overlay._orig_lexists(resolved.state_target):
                        path = resolved.encode_state()
            return overlay._orig_os_open(path, flags, mode, dir_fd=dir_fd)

        def wrapped_mkdir(path: Any, mode: int = 0o777, *, dir_fd: int | None = None) -> None:
            if dir_fd is None:
                resolved = overlay.resolve_dir(path)
                if resolved is not None:
                    if overlay._orig_isdir(resolved.state_target) or overlay._orig_isdir(
                        resolved.real_target
                    ):
                        overlay.ensure_dir(resolved.state_target)
                        raise FileExistsError(
                            errno.EEXIST,
                            "Cannot create a file when that file already exists",
                            path,
                        )
                    overlay.materialize_parent(resolved)
                    overlay._orig_mkdir(resolved.encode_state(), mode)
                    return
            overlay._orig_mkdir(path, mode, dir_fd=dir_fd)

        def wrapped_stat(
            path: Any, *, dir_fd: int | None = None, follow_symlinks: bool = True
        ) -> os.stat_result:
            if dir_fd is None:
                resolved = overlay.resolve_query(path)
                if resolved is not None and overlay._orig_lexists(resolved.state_target):
                    path = resolved.encode_state()
            return overlay._orig_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

        def wrapped_lstat(path: Any, *, dir_fd: int | None = None) -> os.stat_result:
            if dir_fd is None:
                resolved = overlay.resolve_query(path)
                if resolved is not None and overlay._orig_lexists(resolved.state_target):
                    path = resolved.encode_state()
            return overlay._orig_lstat(path, dir_fd=dir_fd)

        def wrapped_listdir(path: Any = ".") -> list[Any]:
            pair = overlay._resolve_dir_listing_pair(path)
            if pair is None:
                return overlay._orig_listdir(path)
            real_dir, state_dir, only_dotdirs, is_bytes, _ = pair
            has_state = overlay._orig_isdir(state_dir)
            if not has_state:
                return overlay._orig_listdir(path)
            has_real = overlay._orig_isdir(real_dir)
            state_arg: str | bytes = os.fsencode(state_dir) if is_bytes else state_dir
            state_entries: list[Any] = [
                name
                for name in overlay._orig_listdir(state_arg)
                if (not only_dotdirs or _is_dotdir_name(os.fsdecode(name)))
                and not overlay.is_excluded_real(os.path.join(real_dir, os.fsdecode(name)))
            ]
            if not has_real:
                return state_entries
            seen = {os.path.normcase(os.fsdecode(name)) for name in state_entries}
            merged = list(state_entries)
            for name in overlay._orig_listdir(path):
                if os.path.normcase(os.fsdecode(name)) not in seen:
                    merged.append(name)
            return merged

        def wrapped_scandir(path: Any = ".") -> Any:
            pair = overlay._resolve_dir_listing_pair(path)
            if pair is None:
                return overlay._orig_scandir(path)
            real_dir, state_dir, only_dotdirs, is_bytes, caller_dir = pair
            has_state = overlay._orig_isdir(state_dir)
            if not has_state:
                return overlay._orig_scandir(path)
            has_real = overlay._orig_isdir(real_dir)
            state_arg: str | bytes = os.fsencode(state_dir) if is_bytes else state_dir
            state_it = overlay._orig_scandir(state_arg)
            real_it = None
            if has_real:
                try:
                    real_it = overlay._orig_scandir(path)
                except BaseException:
                    state_it.close()
                    raise
            return _MergedScandirIterator(
                overlay, real_dir, state_it, real_it, caller_dir, only_dotdirs=only_dotdirs
            )

        def wrapped_unlink(path: Any, *, dir_fd: int | None = None) -> None:
            if dir_fd is None:
                resolved = overlay.resolve_file(path)
                if resolved is not None and overlay._orig_lexists(resolved.state_target):
                    path = resolved.encode_state()
            overlay._orig_unlink(path, dir_fd=dir_fd)

        def wrapped_remove(path: Any, *, dir_fd: int | None = None) -> None:
            if dir_fd is None:
                resolved = overlay.resolve_file(path)
                if resolved is not None and overlay._orig_lexists(resolved.state_target):
                    path = resolved.encode_state()
            overlay._orig_remove(path, dir_fd=dir_fd)

        def wrapped_rmdir(path: Any, *, dir_fd: int | None = None) -> None:
            if dir_fd is None:
                resolved = overlay.resolve_dir(path)
                if resolved is not None and overlay._orig_lexists(resolved.state_target):
                    path = resolved.encode_state()
            overlay._orig_rmdir(path, dir_fd=dir_fd)

        def _map_rename_endpoints(src: Any, dst: Any) -> tuple[Any, Any]:
            mapped_src = src
            res_src = overlay.resolve_file(src)
            if res_src is not None and overlay._orig_lexists(res_src.state_target):
                mapped_src = res_src.encode_state()

            mapped_dst = dst
            res_dst = overlay.resolve_file(dst)
            if res_dst is not None and (
                overlay._orig_lexists(res_dst.state_target)
                or overlay.can_shadow_real_file(res_dst.real_target)
            ):
                overlay.materialize_parent(res_dst)
                mapped_dst = res_dst.encode_state()
            return mapped_src, mapped_dst

        def wrapped_replace(
            src: Any,
            dst: Any,
            *,
            src_dir_fd: int | None = None,
            dst_dir_fd: int | None = None,
        ) -> None:
            if src_dir_fd is None and dst_dir_fd is None:
                src, dst = _map_rename_endpoints(src, dst)
            overlay._orig_replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

        def wrapped_rename(
            src: Any,
            dst: Any,
            *,
            src_dir_fd: int | None = None,
            dst_dir_fd: int | None = None,
        ) -> None:
            if src_dir_fd is None and dst_dir_fd is None:
                src, dst = _map_rename_endpoints(src, dst)
            overlay._orig_rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

        def wrapped_chmod(
            path: Any,
            mode: int,
            *,
            dir_fd: int | None = None,
            follow_symlinks: bool = True,
        ) -> None:
            if dir_fd is None:
                resolved = overlay.resolve_file(path)
                if resolved is not None and overlay._orig_lexists(resolved.state_target):
                    path = resolved.encode_state()
            overlay._orig_chmod(path, mode, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

        def wrapped_exists(path: Any) -> bool:
            resolved = overlay.resolve_query(path)
            if resolved is not None and overlay._orig_lexists(resolved.state_target):
                return overlay._orig_exists(resolved.encode_state())
            return overlay._orig_exists(path)

        def wrapped_lexists(path: Any) -> bool:
            resolved = overlay.resolve_query(path)
            if resolved is not None and overlay._orig_lexists(resolved.state_target):
                return True
            return overlay._orig_lexists(path)

        def wrapped_isdir(path: Any) -> bool:
            resolved = overlay.resolve_query(path)
            if resolved is not None and overlay._orig_lexists(resolved.state_target):
                return overlay._orig_isdir(resolved.encode_state())
            return overlay._orig_isdir(path)

        def wrapped_isfile(path: Any) -> bool:
            resolved = overlay.resolve_file(path)
            if resolved is not None and overlay._orig_lexists(resolved.state_target):
                return overlay._orig_isfile(resolved.encode_state())
            return overlay._orig_isfile(path)

        def wrapped_islink(path: Any) -> bool:
            resolved = overlay.resolve_file(path)
            if resolved is not None and overlay._orig_lexists(resolved.state_target):
                return overlay._orig_islink(resolved.encode_state())
            return overlay._orig_islink(path)

        os.open = _NonDescriptorCallable(wrapped_os_open)  # type: ignore[assignment]
        os.mkdir = _NonDescriptorCallable(wrapped_mkdir)  # type: ignore[assignment]
        os.stat = _NonDescriptorCallable(wrapped_stat)  # type: ignore[assignment]
        os.lstat = _NonDescriptorCallable(wrapped_lstat)  # type: ignore[assignment]
        os.listdir = _NonDescriptorCallable(wrapped_listdir)  # type: ignore[assignment]
        os.scandir = _NonDescriptorCallable(wrapped_scandir)  # type: ignore[assignment]
        os.unlink = _NonDescriptorCallable(wrapped_unlink)  # type: ignore[assignment]
        os.remove = _NonDescriptorCallable(wrapped_remove)  # type: ignore[assignment]
        os.rmdir = _NonDescriptorCallable(wrapped_rmdir)  # type: ignore[assignment]
        os.replace = _NonDescriptorCallable(wrapped_replace)  # type: ignore[assignment]
        os.rename = _NonDescriptorCallable(wrapped_rename)  # type: ignore[assignment]
        os.chmod = _NonDescriptorCallable(wrapped_chmod)  # type: ignore[assignment]
        os.path.exists = _NonDescriptorCallable(wrapped_exists)  # type: ignore[assignment]
        os.path.lexists = _NonDescriptorCallable(wrapped_lexists)  # type: ignore[assignment]
        os.path.isdir = _NonDescriptorCallable(wrapped_isdir)  # type: ignore[assignment]
        os.path.isfile = _NonDescriptorCallable(wrapped_isfile)  # type: ignore[assignment]
        os.path.islink = _NonDescriptorCallable(wrapped_islink)  # type: ignore[assignment]


def _parse_excluded_env(raw: str) -> tuple[str, ...]:
    if not raw.strip():
        return ()
    parsed = json.loads(raw)
    if not isinstance(parsed, list):
        raise ValueError("CLIO_FENCE_HOME_EXCLUDED must decode to a JSON list")
    return tuple(str(item) for item in parsed if isinstance(item, str) and item.strip())


def _activate() -> None:
    """Activate the Windows home-state overlay when configured by the fence shim."""
    if os.name != "nt":
        return
    if getattr(sys, _ACTIVE_ATTR, False):
        return
    state_dir = os.environ.get("CLIO_FENCE_HOME_STATE", "")
    userprofile = os.environ.get("USERPROFILE", "")
    if not state_dir.strip() or not userprofile.strip():
        return
    real_norm = os.path.normcase(os.path.abspath(_strip_extended_prefix(userprofile))).rstrip("\\/")
    state_norm = os.path.normcase(os.path.abspath(_strip_extended_prefix(state_dir))).rstrip("\\/")
    if real_norm == state_norm:
        return
    excluded = _parse_excluded_env(os.environ.get("CLIO_FENCE_HOME_EXCLUDED", ""))
    _HomeStateOverlay(userprofile, state_dir, excluded).install()
    setattr(sys, _ACTIVE_ATTR, True)


def _chain_downstream() -> None:
    """Execute the next ``sitecustomize`` module on ``sys.path`` after this package."""
    here = os.path.normcase(os.path.abspath(os.path.dirname(__file__)))
    other_paths = [
        entry
        for entry in sys.path
        if isinstance(entry, str) and os.path.normcase(os.path.abspath(entry)) != here
    ]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", other_paths)
    if spec is None or spec.loader is None:
        return
    module = sys.modules.get(__name__)
    if module is None:
        return
    if spec.origin is not None:
        module.__file__ = spec.origin
    module.__spec__ = spec
    spec.loader.exec_module(module)


_activate()
_chain_downstream()
