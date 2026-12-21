"""Secrets in ``mcp.yaml`` live in CLIO's secret store, referenced as ``${secret.<key>}``.

A server's ``env`` value or ``headers`` value under a credential name (an API key, a token,
``Authorization``) is moved out of the person's ``mcp.yaml`` into the secret store
(``storage-auth/mcp_oauth_tokens.json``, the server's own entry), and the declaration keeps
the reference ``${secret.<key>}``. The value is put back only when the server starts
(:func:`fill`). So every stored secret sits under one folder, which the shipped read rule
``read-stored-secrets`` keeps from every tool and fenced command, while ``mcp.yaml`` itself
stays ordinary readable configuration.

:func:`move_out` runs on every write of the user ``mcp.yaml``
(:mod:`clio_agent.gact.mcp_user_configuration`) and once at boot over an existing file.
A value that already references something (``${VAR}``, ``${need.x}``) is left as written.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from clio_agent.runtime.report_redaction import is_sensitive_name

if TYPE_CHECKING:
    from clio_agent.tools.mcp_config import MCPServerSpec
    from clio_agent.tools.mcp_durable_oauth import VaultTokenStorage

logger = logging.getLogger(__name__)

NON_SECRET_HTTP_HEADERS: frozenset[str] = frozenset({"accept", "content-type", "user-agent"})

#: ``${secret.<key>}``: the server's stored secret ``<key>``.
SECRET_REFERENCE = re.compile(r"\$\{secret\.([A-Za-z0-9_.-]+)\}")
#: The store entry's server key: not a URL, so it never collides with a sign-in.
_SERVER_KEY = "clio-server-secrets"
_SECTIONS = ("env", "headers")


def _store(server: str) -> VaultTokenStorage:
    from clio_agent.tools.mcp_durable_oauth import VaultTokenStorage  # noqa: PLC0415

    return VaultTokenStorage(_SERVER_KEY, connection_id=server)


def fill(server: str, mapping: Mapping[str, str]) -> dict[str, str]:
    """``mapping`` (env or headers) with each ``${secret.<key>}`` replaced by its secret.

    A reference with no stored secret is left as written, so the server's own error names it.
    """
    if not any(SECRET_REFERENCE.search(str(value)) for value in mapping.values()):
        return dict(mapping)
    stored = _store(server).secret_values()

    def _sub(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in stored:
            logger.warning("reason=mcp_secret_missing server=%s key=%s", server, key)
            return match.group(0)
        return stored[key]

    return {str(k): SECRET_REFERENCE.sub(_sub, str(v)) for k, v in mapping.items()}


def fill_spec(server: str, spec: MCPServerSpec) -> MCPServerSpec:
    """A server spec (``env`` and ``headers``) with its ``${secret.<key>}`` references filled."""
    return replace(spec, env=fill(server, spec.env), headers=fill(server, spec.headers))


def _key(section: str, name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", f"{section}.{name}")


def move_out(document: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """``document`` with each inline secret moved into the store; the moved ``server.key``s."""
    servers = document.get("mcp_servers")
    if not isinstance(servers, Mapping):
        return dict(document), []
    moved: list[str] = []
    rewritten: dict[str, Any] = {}
    for name, declaration in servers.items():
        if not isinstance(declaration, Mapping):
            rewritten[name] = declaration
            continue
        updated = dict(declaration)
        changes: dict[str, str | None] = {}
        for section in _SECTIONS:
            values = declaration.get(section)
            if not isinstance(values, Mapping):
                continue
            kept = dict(values)
            for item, value in values.items():
                if not isinstance(value, str) or "${" in value or not value.strip():
                    continue
                if section == "headers":
                    # Treat every HTTP header as secret except known non-secret metadata headers.
                    if str(item).strip().lower() in NON_SECRET_HTTP_HEADERS:
                        continue
                elif not is_sensitive_name(str(item)):
                    continue
                key = _key(section, str(item))
                changes[key] = value
                kept[item] = f"${{secret.{key}}}"
                moved.append(f"{name}.{key}")
            updated[section] = kept
        if changes:
            _store(str(name)).set_secret_values(changes)
        rewritten[name] = updated
    result = dict(document)
    result["mcp_servers"] = rewritten
    return result, moved


__all__ = ["SECRET_REFERENCE", "fill", "fill_spec", "move_out"]
