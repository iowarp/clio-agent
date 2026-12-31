"""``@file.h5::/entry/data``: a workspace-file reference to one object inside an HDF5 file.

The locator rides in the reference id, after ``::`` (the silx/NeXus file-plus-object
URL convention; a single ``:`` would clash with Windows drive letters). A name that
itself contains ``::`` still resolves as a plain file: the split applies only when
the whole id is not an existing file and the part after ``::`` is an absolute HDF5
path.

Admission resolves the object through :mod:`clio_agent.gact.hdf5_objects`, whose links never
leave the workspace, and the agent gets a short summary of what was referenced. While such a
mention is typed, the reference search lists the group it names (:func:`mentioned_objects`).
h5py loads on the first use, not with the app.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

LOCATOR_SEPARATOR = "::"
#: The names of HDF5 files, and of the formats built on it.
SUFFIXES = frozenset({".h5", ".hdf5", ".he5", ".nxs", ".nc", ".nc4"})


class LocatorError(ValueError):
    """The object a locator names cannot be referenced; ``code`` is the hdf5 refusal."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def split_locator(root: Path, ref_id: str) -> tuple[str, str]:
    """Split ``data/run.h5::/entry/data`` into the file id and the object path."""

    file_id, separator, locator = ref_id.partition(LOCATOR_SEPARATOR)
    if not separator or not locator.startswith("/") or (root / ref_id).is_file():
        return ref_id, ""
    return file_id, locator


def locator_summary(root: Path, path: Path, locator: str) -> dict[str, Any]:
    """The summary of ``locator`` in ``path``; raises :class:`LocatorError` when unusable."""

    from clio_agent.gact import hdf5_objects  # noqa: PLC0415 - h5py loads per reference

    return hdf5_objects.object_summary(path, hdf5_objects.Roots((root, path.parent)), locator)


def mentioned_objects(root: Path, path: Path, file_id: str, locator: str) -> list[dict[str, Any]]:
    """The reference rows of a mention that is being typed: ``locator`` is ``/group/`` and what was
    typed after it. Raises :class:`LocatorError`."""

    from clio_agent.gact import hdf5_objects  # noqa: PLC0415 - h5py loads per reference
    from clio_agent.gact.context_reference_result import reference_result  # noqa: PLC0415

    folder, _, typed = locator.rpartition("/")
    found = hdf5_objects.group_objects(
        path, hdf5_objects.Roots((root, path.parent)), folder or "/", typed
    )
    return [
        reference_result(
            kind="workspace_file",
            ref_id=f"{file_id}{LOCATOR_SEPARATOR}{folder}/{name}",
            label=f"{path.name} › {folder}/{name}",
            detail=detail,
            revision="",
            media_type="application/x-hdf5",
            navigation={"path": file_id, "locator": f"{folder}/{name}", "hdf5_kind": kind},
        )
        for name, kind, detail in found
    ]
