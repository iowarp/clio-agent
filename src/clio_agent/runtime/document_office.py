"""Which LibreOffice the document tools use, and where its seeded profiles live."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from clio_agent import paths
from clio_agent.runtime.execution_environment import bundled_root

logger = logging.getLogger(__name__)


def _bundled_office() -> Path | None:
    """The runtime's own LibreOffice: unpacked in the runtime, or from its documents bundle."""
    from clio_agent.runtime.bundled_archives import ensure_bundled_archive  # noqa: PLC0415
    from clio_agent.runtime.document_stack.office import executable  # noqa: PLC0415

    bundled = bundled_root()
    if bundled is None:
        return None
    if executable(bundled / "documents" / "office"):
        return bundled / "documents" / "office"
    try:
        documents = ensure_bundled_archive("documents", runtime=bundled)
    except Exception:  # noqa: BLE001 - recorded in the bundle status; the private renderer is used
        return None
    if documents is not None and executable(documents / "office"):
        return documents / "office"
    return None


def office_runtime_root() -> Path:
    """Select the relocated bundled renderer or this user's private cache."""
    from clio_agent.runtime.document_stack.office import VERSION

    return _bundled_office() or paths.user_cache_dir() / "document-office" / VERSION


def office_profile_templates() -> Path:
    """Hold each Office build's seeded first-start profile for this user."""
    return paths.user_cache_dir() / "lo"


def office_profile_starter(office_root: Path) -> Path | None:
    """Return the first-start profile laid out beside the bundled renderer, if any."""
    from clio_agent.runtime.document_stack.office import PROFILE_STARTER

    if office_root != _bundled_office():
        return None
    starter = office_root.parent / PROFILE_STARTER
    return starter if starter.is_file() else None


def prepare_office_runtime(
    *,
    timings: dict[str, float] | None = None,
    progress: Callable[[str], None] | None = None,
) -> str:
    """Use an installed renderer that converts, else provision a private verified one.

    ``timings``, when given, receives the renderer's unpack and seed seconds.
    """
    from clio_agent.runtime.document_stack.office import ensure_office, seed_profile
    from clio_agent.runtime.document_stack.process import find_native

    managed_root = office_runtime_root()
    native = find_native("soffice")
    if native and not Path(native).resolve().is_relative_to(managed_root.resolve()):
        if progress is not None:
            progress("Getting Office ready (first time only)...")
        if seed_profile(Path(native), office_profile_templates()):
            return native
        logger.warning(
            "reason=office_native_unusable: %s could not convert a Word document; "
            "using CLIO's own renderer",
            native,
        )
    # A discovered managed executable still needs its host-side access repair.
    return ensure_office(
        managed_root,
        profile_templates=office_profile_templates(),
        profile_starter=office_profile_starter(managed_root),
        timings=timings,
        progress=progress,
    )
