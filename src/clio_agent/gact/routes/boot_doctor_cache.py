"""Fingerprint-keyed cache for the boot-time doctor report.

A full cold doctor pass imports optional tool stacks (``fastmcp``, ``key_value``,
``docket``, ``shell_server``) and takes 4-6 s on Windows. When the installation
and configuration have not changed since the last boot, reusing the cached
``RuntimeReport`` lets warm launches skip that scan while still surfacing live
``clio_core`` / ``default_marketplace`` / ``readiness`` state on ``/v1/health``.
Explicit ``/v1/system/doctor`` and ``clio doctor`` calls always run live probes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from clio_agent import __version__, paths
from clio_agent.runtime.status import IntegrationState, IntegrationStatus, RuntimeReport

logger = logging.getLogger(__name__)

_CACHE_VERSION = 2
_CACHE_FILENAME = "boot_doctor_cache.json"


def _stat_token(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return "missing"
    return f"{st.st_mtime_ns}:{st.st_size}"


def _overlay_token() -> str:
    """The managed-package overlay's installed entries (support installs land there)."""
    from clio_agent.runtime import package_overlay  # noqa: PLC0415

    try:
        if not package_overlay.overlay_in_use():
            return "unused"
        directory = package_overlay.overlay_dir()
        names = sorted(entry.name for entry in directory.iterdir())
    except OSError:
        return "missing"
    return hashlib.sha256("\n".join(names).encode("utf-8")).hexdigest()[:16]


def provider_support_restoring() -> bool:
    """Whether provider support is being restored, so a doctor report would go stale."""
    from clio_agent.providers.support_restore import RESTORER  # noqa: PLC0415

    return any(job.state == "restoring" for job in RESTORER.jobs())


def compute_boot_doctor_fingerprint() -> str:
    """Return a cheap fingerprint covering installation, config, packages and plugin state."""
    parts = [
        f"v={__version__}",
        f"py={os.path.normcase(os.path.realpath(sys.executable))}:{_stat_token(Path(sys.executable))}",
        f"overlay={_overlay_token()}",
        f"cfg={_stat_token(paths.user_config_dir() / 'config.yaml')}",
        f"plugins={_stat_token(paths.user_data_dir() / 'plugins' / 'state.json')}",
        f"sandbox={os.environ.get('CLIO_SANDBOX_MODE', '')}",
        f"home={os.path.normcase(os.path.realpath(str(paths.user_config_dir())))}",
    ]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _cache_path() -> Path:
    return paths.user_cache_dir() / _CACHE_FILENAME


def load_cached_boot_report(fingerprint: str) -> RuntimeReport | None:
    """Return the cached boot ``RuntimeReport`` if ``fingerprint`` matches, else ``None``."""
    try:
        raw = json.loads(_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    if raw.get("version") != _CACHE_VERSION or raw.get("fingerprint") != fingerprint:
        return None
    rows_raw = raw.get("integrations")
    if not isinstance(rows_raw, list) or not rows_raw:
        return None
    integrations: list[IntegrationStatus] = []
    for item in rows_raw:
        if not isinstance(item, dict):
            return None
        try:
            integrations.append(
                IntegrationStatus(
                    name=str(item["name"]),
                    state=IntegrationState(str(item["state"])),
                    summary=str(item["summary"]),
                    config_source=str(item.get("config_source", "")),
                    next_action=str(item.get("next_action", "")),
                    details=dict(item["details"]) if isinstance(item.get("details"), dict) else {},
                    required=bool(item.get("required", False)),
                )
            )
        except (KeyError, TypeError, ValueError):
            return None
    return RuntimeReport(integrations=integrations)


def save_cached_boot_report(fingerprint: str, report: RuntimeReport) -> None:
    """Atomically store ``report`` under ``fingerprint`` for subsequent warm launches."""
    path = _cache_path()
    payload: dict[str, Any] = {
        "version": _CACHE_VERSION,
        "fingerprint": fingerprint,
        "integrations": [
            {
                "name": row.name,
                "state": row.state.value,
                "summary": row.summary,
                "config_source": row.config_source,
                "next_action": row.next_action,
                "details": row.details,
                "required": row.required,
            }
            for row in report.integrations
        ],
    }
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        logger.debug("boot doctor cache write skipped path=%s error=%r", path, exc)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
