"""One object inside an HDF5 file of the workspace: what it is, and what a group holds.

For ``@file.h5::/entry/data`` in a message (:mod:`clio_agent.gact.context_reference_hdf5`): the
composer lists a group's objects, and the agent gets a short summary of the one that was picked.
No data is read. The person looks into a file with the viewer of the ``hdf5`` plugin.

HDF5 follows links on its own, so every hop is walked here, one link at a time. A link to another
file is followed only when that is an existing file of the workspace or of the open file's folder.
"""

from __future__ import annotations

import contextlib
import posixpath
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from clio_agent import conf
from clio_agent.gact.context_reference_hdf5 import LocatorError

MAX_LINK_HOPS = 32
#: The most objects one listing holds: what is typed after the group narrows it down.
MAX_LISTED = 1000


@dataclass(frozen=True)
class Roots:
    """Folders a link may lead into: the workspace and the opened file's own folder."""

    folders: tuple[Path, ...]

    def contains(self, target: Path) -> bool:
        return any(target == root or target.is_relative_to(root) for root in self.folders)


def _parts(path: str) -> list[str]:
    return [part for part in posixpath.normpath(path).split("/") if part not in ("", ".")]


class _Walk:
    """Resolve paths to h5py objects, opening linked files on an exit stack."""

    def __init__(self, stack: contextlib.ExitStack, top: h5py.File, roots: Roots) -> None:
        self._stack, self._top, self._roots = stack, top, roots

    def entity(self, path: str) -> Any:
        """The object at ``path``, or the link itself when it cannot be followed."""

        return self._resolve(self._top, _parts(path), path, 0)

    def _resolve(self, file: h5py.File, parts: list[str], path: str, hops: int) -> Any:
        # ``inner`` is always reached by hard links in ``file``, so asking for the next
        # link with ``getlink=True`` never makes HDF5 follow anything by itself.
        inner = "/"
        while parts:
            candidate = posixpath.join(inner, parts.pop(0))
            link = file.get(candidate, getlink=True)
            if link is None:
                raise LocatorError(404, "hdf5_path_not_found", f"{path} is not in the file")
            if isinstance(link, h5py.HardLink):
                inner = candidate
                continue
            if hops >= MAX_LINK_HOPS:
                raise LocatorError(422, "hdf5_link_loop", f"too many links resolving {path}")
            holder, target = self._followed(file, link, inner)
            if holder is None:
                if parts:
                    raise LocatorError(
                        403,
                        "hdf5_link_outside_workspace",
                        f"{candidate} links to a file outside the workspace, or to none",
                    )
                return link
            try:
                return self._resolve(holder, target + parts, path, hops + 1)
            except LocatorError as exc:
                if parts or exc.code != "hdf5_path_not_found":
                    raise
                return link
        return file[inner]

    def _followed(
        self, file: h5py.File, link: Any, inner: str
    ) -> tuple[h5py.File | None, list[str]]:
        """The file a link leads into, ``None`` when it may not be read, and the path there."""

        if isinstance(link, h5py.SoftLink):
            return file, _parts(posixpath.join(inner, link.path))
        target = (Path(file.filename).parent / link.filename).resolve()
        if not self._roots.contains(target) or not target.is_file():
            return None, []
        return self._stack.enter_context(h5py.File(target, "r")), _parts(link.path)


@contextlib.contextmanager
def _opened(path: Path, roots: Roots) -> Iterator[_Walk]:
    """Open ``path`` read-only; linked files close with it."""

    with contextlib.ExitStack() as stack:
        try:
            top = stack.enter_context(h5py.File(path, "r"))
        except OSError as exc:
            raise LocatorError(
                422, "hdf5_unreadable", f"{path.name} is not a readable HDF5 file"
            ) from exc
        yield _Walk(stack, top, roots)


def _resolved(walk: _Walk, path: str) -> Any:
    entity = walk.entity(path)
    if isinstance(entity, h5py.SoftLink | h5py.ExternalLink):
        raise LocatorError(
            403, "hdf5_link_outside_workspace", f"{path} is a link that cannot be followed"
        )
    return entity


def _type_name(dtype: np.dtype) -> str:
    if dtype.names:
        return "compound"
    return "string" if h5py.check_string_dtype(dtype) is not None else str(dtype.newbyteorder("="))


def _described(entity: Any) -> tuple[str, str]:
    """The kind of an object, and the words that tell it apart in a list."""

    if isinstance(entity, h5py.Dataset):
        shape = "×".join(map(str, entity.shape or ())) or "scalar"
        return "dataset", f"dataset, {shape}, {_type_name(entity.dtype)}"
    if isinstance(entity, h5py.Group):
        return "group", "group"
    if isinstance(entity, h5py.ExternalLink):
        return "external_link", "link to another file"
    if isinstance(entity, h5py.SoftLink):
        return "soft_link", "link"
    return "datatype", "datatype"


def group_objects(
    target: Path, roots: Roots, group: str, typed: str = ""
) -> list[tuple[str, str, str]]:
    """The objects of ``group`` whose name has ``typed`` in it: name, kind and description."""

    with _opened(target, roots) as walk:
        entity = _resolved(walk, group)
        if not isinstance(entity, h5py.Group):
            raise LocatorError(422, "hdf5_not_a_group", f"{group} is not a group")
        wanted = typed.casefold()
        names = [name for name in entity if wanted in name.casefold()][:MAX_LISTED]
        return [(name, *_described(walk.entity(posixpath.join(group, name)))) for name in names]


def summary_attributes() -> int:
    """Attributes a reference summary carries (``hdf5.summary_attributes``, at least 0)."""
    value = conf.resolve(
        "hdf5.summary_attributes", env="CLIO_HDF5_SUMMARY_ATTRIBUTES", default=20, cast=conf.as_int
    )
    if value < 0:
        raise ValueError(f"hdf5.summary_attributes must be at least 0, not {value}")
    return value


def summary_text_chars() -> int:
    """How long one text attribute in a reference summary may be (at least 2)."""
    value = conf.resolve(
        "hdf5.summary_text_chars", env="CLIO_HDF5_SUMMARY_TEXT_CHARS", default=200, cast=conf.as_int
    )
    if value < 2:
        raise ValueError(f"hdf5.summary_text_chars must be at least 2, not {value}")
    return value


def object_summary(target: Path, roots: Roots, locator: str) -> dict[str, Any]:
    """What one object in ``target`` is.

    Kind, shape and dtype (or child count for a group) plus up to
    :func:`summary_attributes` short attributes such as ``NX_class`` and ``units``.
    The agent reads values with the hdf5 tools.
    """

    with _opened(target, roots) as walk:
        entity = _resolved(walk, locator)
        summary: dict[str, Any] = {"path": locator}
        if isinstance(entity, h5py.Dataset):
            summary.update(kind="dataset", shape=list(entity.shape or ()), dtype=str(entity.dtype))
        elif isinstance(entity, h5py.Group):
            summary.update(kind="group", children=len(entity))
        else:
            summary["kind"] = "datatype"
        summary["attributes"] = _short_attributes(entity.attrs)
        return summary


#: Attributes the netCDF library and dimension scales keep for themselves.
_BOOKKEEPING_ATTRIBUTES = frozenset(
    {"DIMENSION_LIST", "REFERENCE_LIST", "CLASS", "NAME", "_Netcdf4Dimid", "_Netcdf4Coordinates"}
)


def _plain(value: Any) -> Any:
    """A JSON-safe attribute value: nested arrays, references and bytes made plain."""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, np.ndarray):
        if value.size > 8:
            return f"<array {list(value.shape)}>"
        return [_plain(item) for item in value.ravel().tolist()]
    if isinstance(value, np.generic):
        return _plain(value.item())
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _short_attributes(attrs: h5py.AttributeManager) -> dict[str, Any]:
    out: dict[str, Any] = {}
    text_chars = summary_text_chars()
    names = [name for name in attrs.keys() if name not in _BOOKKEEPING_ATTRIBUTES]
    for name in names[: summary_attributes()]:
        try:
            value = _plain(attrs[name])
        except (OSError, TypeError, ValueError):  # an unreadable attribute type
            out[name] = "<unreadable>"
            continue
        if isinstance(value, list) and len(value) == 1:
            value = value[0]
        if isinstance(value, str) and len(value) > text_chars:
            value = value[: text_chars - 1] + "…"
        out[name] = value
    return out
