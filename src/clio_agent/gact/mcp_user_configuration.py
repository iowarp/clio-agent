"""Atomic user-level MCP declaration persistence.

The user ``mcp.yaml`` is shared by every workspace.  This module owns the
read/modify/write transaction so configuration routes never replace unrelated
top-level settings or sibling server declarations.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from clio_agent import paths
from clio_agent.platform_paths import atomic_write_text
from clio_agent.tools.mcp_config import _validate_server_name
from clio_agent.tools.mcp_secrets import move_out

_CONFIG_LOCK = threading.RLock()
logger = logging.getLogger(__name__)


class McpUserConfigurationError(ValueError):
    """The durable user MCP configuration could not be read or updated safely."""


def validate_user_mcp_server_name(name: str) -> None:
    """Reject names that cannot form a valid runtime MCP tool namespace."""

    error = _validate_server_name(name)
    if error is not None:
        raise McpUserConfigurationError(error)


def user_mcp_configuration_path() -> Path:
    """Return the active user's durable MCP declaration path."""

    return paths.user_config_dir() / "mcp.yaml"


def _read_document(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except UnicodeDecodeError:
        raise McpUserConfigurationError("mcp.yaml is not valid UTF-8.") from None
    except (OSError, yaml.YAMLError) as exc:
        raise McpUserConfigurationError(f"could not read {path}: {exc}") from exc
    if not isinstance(loaded, Mapping):
        raise McpUserConfigurationError(f"{path} must contain a YAML mapping")
    document = dict(loaded)
    labels = document.get("mcp_service_labels")
    if labels is not None and not isinstance(labels, Mapping):
        raise McpUserConfigurationError(f"{path} mcp_service_labels must be a mapping")
    servers = document.get("mcp_servers", {})
    if servers is None:
        document["mcp_servers"] = {}
    elif not isinstance(servers, Mapping):
        raise McpUserConfigurationError(f"{path} mcp_servers must be a mapping")
    else:
        document["mcp_servers"] = dict(servers)
    return document


def _write_document(path: Path, document: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    document, moved = move_out(document)
    if moved:
        logger.info("reason=mcp_secrets_moved count=%d", len(moved))
    rendered = yaml.safe_dump(
        dict(document),
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
    )
    try:
        atomic_write_text(path, rendered, file_mode=0o600)
    except OSError as exc:
        raise McpUserConfigurationError(f"could not write {path}: {exc}") from exc


def move_user_mcp_secrets_out() -> list[str]:
    """Move the inline secrets of an existing user `mcp.yaml` into the secret store, in place.

    Runs once per boot; a file that cannot be read is left alone and reported.
    """
    with _CONFIG_LOCK:
        path = user_mcp_configuration_path()
        try:
            document = _read_document(path)
        except McpUserConfigurationError as exc:
            logger.warning("reason=mcp_secrets_unmoved error=%s", exc)
            return []
        rewritten, moved = move_out(document)
        if moved:
            _write_document(path, rewritten)
        return moved


def get_user_mcp_server(name: str) -> dict[str, Any] | None:
    """Read one named user-level MCP declaration."""

    with _CONFIG_LOCK:
        document = _read_document(user_mcp_configuration_path())
        declaration = document.get("mcp_servers", {}).get(name)
        return dict(declaration) if isinstance(declaration, Mapping) else None


def list_user_mcp_servers() -> dict[str, dict[str, Any]]:
    """Every user-level MCP declaration, by name."""

    with _CONFIG_LOCK:
        document = _read_document(user_mcp_configuration_path())
        servers = document.get("mcp_servers", {})
        return {
            str(name): dict(value) for name, value in servers.items() if isinstance(value, Mapping)
        }


def set_user_mcp_server(
    name: str, declaration: Mapping[str, Any], *, label: str | None = None
) -> dict[str, Any]:
    """Create or replace one named declaration with an atomic file swap."""

    validate_user_mcp_server_name(name)
    with _CONFIG_LOCK:
        path = user_mcp_configuration_path()
        document = _read_document(path)
        servers = dict(document.get("mcp_servers", {}))
        servers[name] = dict(declaration)
        document["mcp_servers"] = servers
        if label is not None:
            labels = dict(document.get("mcp_service_labels") or {})
            labels[name] = label[:120]
            document["mcp_service_labels"] = labels
        _write_document(path, document)
        return dict(servers[name])


def user_mcp_labels() -> dict[str, str]:
    """Read human names separately from executable transport declarations."""
    with _CONFIG_LOCK:
        labels = _read_document(user_mcp_configuration_path()).get("mcp_service_labels") or {}
        return (
            {str(key): value for key, value in labels.items() if isinstance(value, str)}
            if isinstance(labels, Mapping)
            else {}
        )


def remove_user_mcp_server(name: str) -> bool:
    """Remove one named declaration while preserving every unrelated value."""

    with _CONFIG_LOCK:
        path = user_mcp_configuration_path()
        document = _read_document(path)
        servers = dict(document.get("mcp_servers", {}))
        removed = servers.pop(name, None) is not None
        if not removed:
            return False
        document["mcp_servers"] = servers
        labels = dict(document.get("mcp_service_labels") or {})
        labels.pop(name, None)
        document["mcp_service_labels"] = labels
        _write_document(path, document)
        return True
