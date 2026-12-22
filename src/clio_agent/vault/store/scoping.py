"""Deterministic multi-home isolation for OS credential store service namespaces.

Default CLIO homes use ``service = "ai.iowarp.clio"``. Relocated or test homes
receive ``service = "ai.iowarp.clio.home-<12hex>"`` derived from the canonical
resolved config directory path.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from clio_agent.vault.paths_internal import (
    Platform,
    default_user_config_dir,
    home_vault_override,
)
from clio_agent.vault.store.windows_acl import write_private_text

__all__ = [
    "DEFAULT_SERVICE",
    "HOME_SCOPE_FILE",
    "HomeScope",
    "persist_home_scope",
    "resolve_home_scope",
]

DEFAULT_SERVICE = "ai.iowarp.clio"
HOME_SCOPE_FILE = "home_scope.json"
_HOME_OVERRIDES = ("CLIO_AGENT_HOME", "CLIO_USER_DIR", "CLIO_AGENT_CONFIG_DIR")


@dataclass(frozen=True)
class HomeScope:
    """Resolved isolation identity for one CLIO home."""

    home_scope: str
    service_name: str
    config_dir: Path
    is_default: bool


def _canonical_path_key(path: Path, *, platform: str | None = None) -> str:
    resolved = path.expanduser().resolve()
    text = str(resolved)
    plat = platform or sys.platform
    if plat in {"win32", "darwin"}:
        return text.casefold()
    return text


def _platform_arg(platform: str | None) -> Platform | None:
    if platform is None:
        return None
    if platform in {"win32", "windows"}:
        return "windows"
    if platform in {"darwin", "macos"}:
        return "macos"
    return "linux"


def resolve_home_scope(
    *,
    config_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> HomeScope:
    """Compute the deterministic ``HomeScope`` for the current or given config dir.

    A vault shared from another home (``CLIO_HOME_VAULT_DIR``) keeps the scope of the home
    it belongs to, so its secrets are found under the service name they were saved with.
    """
    source = os.environ if env is None else env
    plat_arg = _platform_arg(platform)
    shared = home_vault_override(source, platform=plat_arg)
    if shared is not None and (
        config_dir is None
        or _canonical_path_key(config_dir, platform=platform)
        == _canonical_path_key(shared.expanduser().resolve().parent, platform=platform)
    ):
        config_dir = shared.expanduser().resolve().parent
        source = {name: value for name, value in source.items() if name not in _HOME_OVERRIDES}
    has_override = bool(
        source.get("CLIO_AGENT_HOME", "").strip()
        or source.get("CLIO_USER_DIR", "").strip()
        or source.get("CLIO_AGENT_CONFIG_DIR", "").strip()
    )

    if config_dir is None:
        resolved_config = default_user_config_dir(env=source, platform=plat_arg)
        if not has_override:
            return HomeScope(
                home_scope="default",
                service_name=DEFAULT_SERVICE,
                config_dir=resolved_config.expanduser().resolve(),
                is_default=True,
            )
    else:
        resolved_config = config_dir.expanduser().resolve()
        if not has_override:
            try:
                default_config = default_user_config_dir(env=source, platform=plat_arg)
                if _canonical_path_key(resolved_config, platform=platform) == _canonical_path_key(
                    default_config, platform=platform
                ):
                    return HomeScope(
                        home_scope="default",
                        service_name=DEFAULT_SERVICE,
                        config_dir=resolved_config,
                        is_default=True,
                    )
            except (RuntimeError, ValueError):
                pass

    canonical = _canonical_path_key(resolved_config, platform=platform)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    scope_id = f"home-{digest}"
    return HomeScope(
        home_scope=scope_id,
        service_name=f"{DEFAULT_SERVICE}.{scope_id}",
        config_dir=resolved_config.expanduser().resolve(),
        is_default=False,
    )


def persist_home_scope(secret_dir: Path, scope: HomeScope) -> Path:
    """Persist ``<secret_dir>/home_scope.json`` with non-secret scope metadata."""
    target = secret_dir / HOME_SCOPE_FILE
    payload = {
        "schema": "clio.secret_home_scope/v1",
        "home_scope": scope.home_scope,
        "config_dir": str(scope.config_dir),
        "service": scope.service_name,
        "is_default": scope.is_default,
    }
    write_private_text(target, json.dumps(payload, indent=2) + "\n")
    return target
