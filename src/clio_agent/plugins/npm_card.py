"""What a person is told of a plugin's npm packages before they trust it: which, where from, how
large."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.npm_lock import NpmLock

if TYPE_CHECKING:
    from clio_agent.plugins.records import PluginRecord

__all__ = ["BroughtNpm", "NpmPackageRow", "brought_npm"]

logger = logging.getLogger(__name__)

#: Seconds a registry that did not answer is not asked again for a card. Accepting asks it.
_SILENT_S = 60.0
_SILENT: dict[tuple[str, ...], float] = {}


class NpmPackageRow(BaseModel):
    """One npm package, as it would be installed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    version: str


class BroughtNpm(BaseModel):
    """All npm packages a version installs on this computer, those its own bring along included."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    packages: tuple[NpmPackageRow, ...]
    #: The registries they come from.
    hosts: tuple[str, ...]
    #: About how many bytes they take; ``None``: not known.
    size_bytes: int | None = None


def brought_npm(record: PluginRecord, *, ask: bool = False) -> BroughtNpm | None:
    """What ``record`` brings; ``None`` when it needs none, or they are not known.

    Args:
        record: The version.
        ask: Ask the registry where nothing says yet. What is found is what accepting installs.
    """

    from clio_agent.plugins.npm_lock import brought_lock  # noqa: PLC0415
    from clio_agent.plugins.npm_locks import look_up  # noqa: PLC0415 - import cycle
    from clio_agent.plugins.personal_versions import PACKAGE, npm_lock_of  # noqa: PLC0415

    needs, root = record.npm_requirements, Path(record.root)
    if not needs:
        return None
    try:
        lock = npm_lock_of(root) or brought_lock(root, needs)
        silent = time.monotonic() - _SILENT.get(needs, -_SILENT_S) < _SILENT_S
        if lock is None and ask and not silent and root.name == PACKAGE:
            lock = look_up(needs)
        return _said(lock) if lock is not None else None
    except PluginPackagesError as exc:  # accepting it says so, and then nothing is accepted
        _SILENT[needs] = time.monotonic()
        logger.info(
            "npm packages not known reason=%s ref=%s/%s: %s",
            *(exc.reason, record.marketplace, record.id, exc),
        )
        return None


def _said(lock: NpmLock) -> BroughtNpm:
    rows = {(package.name, package.version) for package in lock.packages()}
    return BroughtNpm(
        packages=tuple(NpmPackageRow(name=name, version=v) for name, v in sorted(rows)),
        hosts=lock.hosts(),
        size_bytes=lock.size(),
    )
