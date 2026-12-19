"""Resolve and publish active fenced loopback listeners by workspace or server identity.

Fenced stdio MCP servers and fenced ``shell_bash`` commands run behind
:mod:`clio_agent.runtime.fence_loopback`. When a caller knows an inner loopback port up
front — or before stdout/stderr mentions it — the shared browser, subsequent workspace
shell commands and ``run_python`` scripts use this module to discover active listeners in
the workspace's fenced launches, publish them on demand via :class:`LoopbackPublisher`,
and rewrite loopback addresses to the published ``127.0.0.1`` host port.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from clio_agent.runtime.fence_appcontainer import container_sid as _container_sid
from clio_agent.runtime.fence_loopback import (
    LoopbackPublisher,
    _Server,
    publisher,
    publishing_active,
)
from clio_agent.runtime.fence_ownership import _tree, connections, is_loopback, server_identity

logger = logging.getLogger(__name__)

_LINUX = sys.platform.startswith("linux")
_COMMAND_LOOPBACK = re.compile(
    r"(?P<prefix>(?:https?://)?)(?:localhost|127\.0\.0\.1|\[::1\]):(?P<port>\d{1,5})\b",
    re.IGNORECASE,
)


def shell_identity(workspace: Path | str) -> str:
    """The loopback server identity shared by fenced shell commands in ``workspace``."""

    folder = os.path.normcase(os.path.abspath(str(workspace)))
    return server_identity("shell", "shell", "", folder)


def _match_servers(
    pub: LoopbackPublisher,
    servers: list[_Server],
    port: int,
    table: list[Any] | None,
) -> list[tuple[_Server, str]]:
    matches: list[tuple[_Server, str]] = []
    for server in servers:
        found = pub._locate(server, port, table, quiet=True)
        if found is not None:
            matches.append((server, found[1]))
    return matches


def _safe_publish(pub: LoopbackPublisher, server: _Server, port: int) -> tuple[int, bool] | None:
    try:
        return pub._publish(server, port)
    except Exception as exc:  # noqa: BLE001 - callers keep the original port and log why
        logger.warning(
            "fence loopback resolve failed reason=publish_error port=%s pid=%s error=%r",
            port,
            server.pid,
            exc,
        )
        return None


def publish_port(port: int, identity: str = "") -> int | None:
    """Publish loopback ``port`` for an active fenced server, returning its host port."""

    if not (1 <= port <= 65535) or not publishing_active():
        return None
    pub = publisher()
    with pub._lock:
        outer_ports = {
            entry.host_port[0]
            for entry in pub._published.values()
            if entry.listening and entry.listeners
        }
        if port in outer_ports:
            return port
        servers = list(pub._servers.values())
        published_matches = [
            (pub._identities.get(entry.token, ""), entry.host_port[0])
            for entry in pub._published.values()
            if entry.port == port and entry.listening and entry.listeners
        ]
    if identity:
        for entry_identity, host_port in published_matches:
            if entry_identity == identity:
                return host_port
    table = None if _LINUX else connections()
    matches: list[tuple[_Server, str]] = []
    if identity:
        scoped = [s for s in servers if s.identity == identity]
        matches = _match_servers(pub, scoped, port, table)
        if not matches:
            others = [s for s in servers if s.identity != identity]
            fallback = _match_servers(pub, others, port, table)
            if len({s.identity for s, _ in fallback}) == 1:
                matches = fallback
    else:
        fallback = _match_servers(pub, servers, port, table)
        if len({s.identity for s, _ in fallback}) == 1:
            matches = fallback
    if not matches:
        if len({entry_identity for entry_identity, _ in published_matches}) == 1:
            return published_matches[0][1]
        return None
    chosen = next((s for s, fence in matches if not fence), matches[0][0])
    published = _safe_publish(pub, chosen, port)
    return published[0] if published is not None else None


def published_ports(identity: str) -> dict[int, int]:
    """``{inner_port: host_port}`` for active loopback listeners of ``identity`` needing rewrite."""

    if not identity or not publishing_active():
        return {}
    pub = publisher()
    with pub._lock:
        servers = [s for s in pub._servers.values() if s.identity == identity]
        outer_ports = {
            entry.host_port[0]
            for entry in pub._published.values()
            if entry.listening and entry.listeners
        }
        existing = [
            (entry.port, entry.host_port[0])
            for entry in pub._published.values()
            if entry.listening and entry.listeners and pub._identities.get(entry.token) == identity
        ]
    mapping: dict[int, int] = {}
    seen: set[int] = set()
    for inner_port, host_port in existing:
        seen.add(inner_port)
        if host_port != inner_port:
            mapping[inner_port] = host_port
    if not servers:
        return mapping
    if _LINUX:
        from clio_agent.runtime.fence_service import launch_listening_ports  # noqa: PLC0415

        for server in servers:
            for port in sorted(launch_listening_ports(server.pid)):
                if port in seen:
                    continue
                seen.add(port)
                published = _safe_publish(pub, server, port)
                if published is not None and published[0] != port:
                    mapping[port] = published[0]
        return mapping
    table = connections()
    if not table:
        return mapping
    import psutil  # noqa: PLC0415

    self_pid = os.getpid()
    sid_cache: dict[int, str] = {}
    for server in servers:
        tree = _tree(server.pid)
        container = pub._container(server, quiet=True)
        for conn in table:
            if conn.status != psutil.CONN_LISTEN or not conn.laddr:
                continue
            port = int(conn.laddr.port)
            if (
                port in seen
                or port in outer_ports
                or conn.pid == self_pid
                or not is_loopback(conn.laddr.ip)
            ):
                continue
            pid = conn.pid
            owned = pid in tree
            if not owned and container and pid:
                if pid not in sid_cache:
                    sid_cache[pid] = _container_sid(pid)
                owned = sid_cache[pid] == container
            if not owned:
                continue
            seen.add(port)
            published = _safe_publish(pub, server, port)
            if published is not None and published[0] != port:
                mapping[port] = published[0]
    return mapping


def resolve_url(url: str | None, identity: str = "") -> str | None:
    """Rewrite a loopback HTTP(S) ``url`` to its published ``127.0.0.1`` host port."""

    if not url or not publishing_active():
        return url
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https"):
        return url
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        return url
    if host not in ("127.0.0.1", "localhost", "::1") or port is None:
        return url
    host_port = publish_port(port, identity)
    if host_port is None:
        return url
    userinfo = ""
    if parts.username is not None:
        userinfo = parts.username
        if parts.password is not None:
            userinfo += f":{parts.password}"
        userinfo += "@"
    netloc = f"{userinfo}127.0.0.1:{host_port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def rewrite_command_ports(text: str, mapping: Mapping[int, int]) -> str:
    """Rewrite mapped loopback ``host:port`` references in ``text`` to ``127.0.0.1:<host_port>``."""

    if not mapping or not text:
        return text

    def _replace(match: re.Match[str]) -> str:
        prefix = match.group("prefix")
        if not prefix and match.start() > 0:
            before = text[match.start() - 1]
            if before.isalnum() or before in "._-":
                return match.group(0)
        port = int(match.group("port"))
        mapped = mapping.get(port)
        if mapped is None:
            return match.group(0)
        return f"{prefix}127.0.0.1:{mapped}"

    return _COMMAND_LOOPBACK.sub(_replace, text)


__all__ = [
    "publish_port",
    "published_ports",
    "resolve_url",
    "rewrite_command_ports",
    "shell_identity",
]
