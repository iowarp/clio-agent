"""Owner module for the ``versions`` block on ``GET /v1/capabilities`` (slice A5).

The desktop Versions panel wants, in one place: the agent's own release version,
this backend build's SHA-suffixed identifier, the interpreter it is running on,
the GACT wire-contract version, and the pin/install state of the default
marketplace registry. Building that here (rather than inline in
``routes/system.py``) keeps the route a thin assembly and gives the read a
single, independently testable owner.

Ground rules this module holds itself to (system-cleanup-2026-07.md #775):

* **Cheap and offline on the request path.** The placeholder uses only
  in-process constants. The background snapshot also reads the marketplace
  pin and resolves source metadata, which can run local git subprocesses.
* **Never raises into capabilities.** A version probe is diagnostic, not
  load-bearing. Missing required values use ``"unknown"``; optional source
  and marketplace details stay ``None`` until known.
"""

from __future__ import annotations

import logging
import platform

import clio_agent
from clio_agent.gact.runtime.constants import CONTRACT_VERSION, GACT_BACKEND_VERSION
from clio_agent.gact.types import MarketplaceVersion, VersionInfo

logger = logging.getLogger(__name__)

_UNKNOWN = "unknown"


def _typed(value: str) -> str:
    """Return ``value``, or the typed ``"unknown"`` placeholder when blank."""

    value = value.strip()
    return value or _UNKNOWN


def _marketplace_version() -> MarketplaceVersion | None:
    """The default marketplace's installed revision, or ``None`` before it is installed."""

    from clio_agent.plugins.service import DEFAULT_MARKETPLACE, PluginService  # noqa: PLC0415

    try:
        row = PluginService().store.marketplaces().get(DEFAULT_MARKETPLACE)
    except Exception:  # noqa: BLE001 - a version probe must never break capabilities
        logger.warning("version_info_marketplace_read_failed", exc_info=True)
        return None
    if row is None:
        return None
    return MarketplaceVersion(
        source=_typed(str(row.get("source") or "")),
        ref=_typed(str(row.get("ref") or "")),
        pinned_commit=_typed(str(row.get("commit") if row.get("pinned") else "")),
        installed_commit=_typed(str(row.get("commit") or "")),
        source_id=_typed(str(row.get("id") or "")),
    )


def build_version_info(*, include_marketplace: bool = True) -> VersionInfo:
    """Build the ``versions`` block for ``GET /v1/capabilities``.

    The full version block is collected off the request path by
    :mod:`clio_agent.gact.capabilities_snapshot`.

    Args:
        include_marketplace: ``False`` builds the in-memory placeholder before
            the first snapshot is collected, without probing the store or source.

    Returns:
        A :class:`~clio_agent.gact.types.VersionInfo` with nullable source and
        marketplace metadata.
    """

    versions = VersionInfo(
        clio_agent=_typed(str(getattr(clio_agent, "__version__", "") or "")),
        backend_build=_typed(str(GACT_BACKEND_VERSION or "")),
        python=_typed(platform.python_version()),
        gact_contract=_typed(str(CONTRACT_VERSION or "")),
    )
    if not include_marketplace:
        return versions

    from clio_agent.gact.infrastructure.controller_source import (  # noqa: PLC0415
        controller_branch,
        controller_commit,
        controller_repository,
    )

    try:
        versions.marketplace = _marketplace_version()
    except Exception:  # noqa: BLE001 - marketplace pin is best-effort, never fatal
        logger.warning("version_info_marketplace_build_failed", exc_info=True)
    try:
        versions.source_commit = controller_commit()
        versions.source_branch = controller_branch()
        if versions.source_commit:
            versions.source_repository = controller_repository()
    except Exception:  # noqa: BLE001 - version probe must never break capabilities
        logger.warning("version_info_source_read_failed", exc_info=True)
    return versions
