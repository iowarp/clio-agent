"""The pinned release files of the programs CLIO downloads: one for each kind of computer."""

from __future__ import annotations

import platform
import sys
import sysconfig
from collections.abc import Mapping
from typing import NamedTuple

__all__ = ["Assets", "ReleaseAsset", "host", "size"]


class ReleaseAsset(NamedTuple):
    """One pinned file of a release."""

    #: The end of its name, which tells the computers apart.
    suffix: str
    sha256: str
    #: Bytes to download.
    size: int


#: By ``sys.platform`` and architecture (``amd64``, ``arm64``).
Assets = Mapping[tuple[str, str], ReleaseAsset]


def host() -> tuple[str, str]:
    """This computer, as :data:`Assets` names it."""
    machine = (platform.machine() or sysconfig.get_platform().rsplit("-", 1)[-1]).lower()
    return sys.platform, {"aarch64": "arm64", "x86_64": "amd64"}.get(machine, machine)


def size(assets: Assets) -> int | None:
    """Bytes this computer downloads; ``None`` when the release has no file for it."""
    found = assets.get(host())
    return found.size if found is not None else None
