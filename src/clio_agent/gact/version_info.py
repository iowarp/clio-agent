"""Owner module for the ``versions`` block on ``GET /v1/capabilities`` (slice A5).

The desktop Versions panel wants, in one place: the agent's own release version,
this backend build's SHA-suffixed identifier, the interpreter it is running on,
the GACT wire-contract version, and the pin/install state of the default
marketplace registry. Building that here (rather than inline in
``routes/system.py``) keeps the route a thin assembly and gives the read a
single, independently testable owner.

Ground rules this module holds itself to (system-cleanup-2026-07.md #775):

* **Cheap and offline.** No network call, no subprocess, no git probe --
  updating a marketplace is ``clio-agent plugin update`` (``POST
  /v1/plugins/marketplaces/{name}/update``); this module only reads
  already-resolved in-process constants and the plugin store's marketplace row.
* **Never raises into capabilities.** A version probe is diagnostic, not
  load-bearing -- any failure degrades to the typed ``"unknown"`` placeholder
  (or ``marketplace=None``) rather than turning ``/v1/capabilities`` into a 500.
* **No silent fallback.** Every degraded field is typed (``"unknown"``), not a
  blank string a client would have to guess the meaning of.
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

    Every field is resolved from already-computed, in-process values
    (:data:`clio_agent.__version__`, :data:`GACT_BACKEND_VERSION`,
    :func:`platform.python_version`, :data:`CONTRACT_VERSION`) plus one local
    JSON read for the marketplace pin -- no network access, no subprocess. The
    capabilities route reads it from :mod:`clio_agent.gact.capabilities_snapshot`,
    which refreshes it off the request path.

    Args:
        include_marketplace: ``False`` skips the plugin-store read entirely and
            reports ``marketplace=None`` (the capabilities placeholder used before
            the first snapshot is collected).

    Returns:
        A :class:`~clio_agent.gact.types.VersionInfo`. Never raises: an
        unresolvable scalar field types as ``"unknown"``, and a missing or
        unreadable marketplace source row types as ``marketplace=None``.
    """

    from clio_agent.gact.infrastructure.controller_source import (  # noqa: PLC0415
        controller_branch,
        controller_commit,
        controller_repository,
    )

    marketplace = None
    try:
        if include_marketplace:
            marketplace = _marketplace_version()
    except Exception:  # noqa: BLE001 - marketplace pin is best-effort, never fatal
        logger.warning("version_info_marketplace_build_failed", exc_info=True)
    source_commit = None
    source_branch = None
    source_repository = None
    try:
        source_commit = controller_commit()
        source_branch = controller_branch()
        source_repository = controller_repository() if source_commit else None
    except Exception:  # noqa: BLE001 - version probe must never break capabilities
        logger.warning("version_info_source_read_failed", exc_info=True)
    return VersionInfo(
        clio_agent=_typed(str(getattr(clio_agent, "__version__", "") or "")),
        backend_build=_typed(str(GACT_BACKEND_VERSION or "")),
        python=_typed(platform.python_version()),
        gact_contract=_typed(str(CONTRACT_VERSION or "")),
        marketplace=marketplace,
        source_commit=source_commit,
        source_branch=source_branch,
        source_repository=source_repository,
    )
