"""Doctor check: MCP launcher commands declared by installed plugins must be on PATH.

Plugins declare their MCP servers as stdio launcher commands in their ``mcp.json``
(Agent Plugins 1.0.0). If a declared launcher is not installed
on PATH, the failure otherwise surfaces only at *first spawn* — deep inside the ReAct
loop, three layers downstream as an opaque ``_UnsupportedSessionAgent`` / "tools
unavailable". :func:`clio_agent.tools.mcp_config.transport_for` already raises a precise
:class:`~clio_agent.tools.mcp_config.MCPSpawnError` at spawn time; this module surfaces
the same reality *before* the first spawn, from the doctor, with an actionable
remediation.

The canonical clio-kit tool launcher (``clio-kit mcp-server <name>``) is provisioned by
the installer; when that launcher is missing, the remediation names the pinned
version and distinguishes a managed copy from a standalone tool on PATH.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from clio_agent.runtime.status import IntegrationState, IntegrationStatus
from clio_agent.tools.desktop_mcp_runtime import bundled_module_launcher
from clio_agent.tools.mcp_config import MCPServerSpec

if TYPE_CHECKING:
    from clio_agent.plugins.records import PluginRecord

WhichChecker = Callable[[str], str | None]

# The clio-kit tool launcher and its exact provisioning command. Kept in lockstep with
# install/install.sh + install/install.ps1 (which run this same ``uv tool install``) and
# the marketplace plugins that launch ``clio-kit mcp-server <name>``.
_CLIO_KIT_LAUNCHER = "clio-kit"
CLIO_KIT_INSTALL_COMMAND = "uv tool install clio-kit==2.15.1"
_CLIO_KIT_REMEDIATION = (
    "Repair the CLIO installation if its managed launcher is missing. "
    f"For a separate launcher, run {CLIO_KIT_INSTALL_COMMAND}, then ensure the directory "
    "reported by `uv tool dir --bin` is on PATH for the clio-agent process."
)


def discover_declared_mcp_servers(
    *, env: Mapping[str, str] | None = None, records: Iterable[PluginRecord] | None = None
) -> dict[str, MCPServerSpec]:
    """Discover the MCP servers declared by installed plugins + user/workspace config.

    Mirrors ``ClioAgent._build_tool_gateway`` / the ``/v1/mcp`` route: merge every
    installed plugin's ``mcp.json`` servers (plugin scope) with the
    user/workspace ``mcp.yaml`` scopes via
    :func:`clio_agent.tools.mcp_config.load_mcp_servers`.

    Args:
        env: Environment mapping used for ``${VAR}`` expansion in ``mcp.yaml``
            (defaults to the process environment when ``None``).
        records: The plugin records whose servers are merged (every usable record
            of the plugin store when ``None``).

    Returns:
        A ``{name: MCPServerSpec}`` mapping of every declared server.
    """
    from clio_agent.gact.mcp_user_configuration import (
        McpUserConfigurationError,
        list_user_mcp_servers,
    )
    from clio_agent.plugins.server_rows import server_row
    from clio_agent.plugins.servers import server_declarations
    from clio_agent.plugins.service import PluginService
    from clio_agent.tools.mcp_config import load_mcp_servers

    if records is None:
        records = PluginService().store.records()
    try:
        saved_connections = list_user_mcp_servers()
    except McpUserConfigurationError as exc:
        # Still run the per-file merge below so doctor records the bad scope.
        logging.getLogger(__name__).warning("reason=mcp_connections_unavailable error=%s", exc)
        saved_connections = {}
    rows = {
        name: server_row(record, name, spec)
        for record in records
        for name, spec in record.mcp_servers.items()
        if not (
            isinstance(spec, Mapping)
            and spec.get("type") == "clio-connection"
            and str(spec.get("connection") or "") not in saved_connections
        )
    }
    # Doctor and health have no workspace: the user file and the launch folder are
    # what they report on. Workspace gateways pass their own root (#1300).
    return load_mcp_servers(
        plugin_servers=server_declarations(rows, connections=saved_connections),
        env=env,
    )


def _remediation_for(command: str) -> str:
    """Return the actionable remediation string for a missing launcher ``command``."""
    if command == _CLIO_KIT_LAUNCHER:
        return _CLIO_KIT_REMEDIATION
    return (
        f"Install the launcher {command!r} and ensure it is on PATH for the "
        "clio-agent process (it backs a declared MCP server)."
    )


def probe_mcp_launchers(
    *,
    specs: Mapping[str, MCPServerSpec] | None = None,
    which: WhichChecker | None = None,
    env: Mapping[str, str] | None = None,
) -> list[IntegrationStatus]:
    """Report a structured finding for each declared stdio MCP launcher missing on PATH.

    A doctor sub-check: for every stdio MCP server declared by an installed plugin (or the
    user/workspace ``mcp.yaml``) whose launcher command does not resolve on PATH, emit
    one :class:`~clio_agent.runtime.status.IntegrationStatus` naming the command and its
    remediation. This surfaces — before the first spawn — the exact precondition
    :func:`clio_agent.tools.mcp_config.transport_for` would otherwise only raise at spawn
    time. A launcher that *is* on PATH yields no status (it is not a problem to report).

    Args:
        specs: Declared servers to check; discovered via
            :func:`discover_declared_mcp_servers` when ``None`` (injected for tests).
        which: Launcher resolver (defaults to the one spawns use,
            :func:`clio_agent.runtime.managed_launchers.resolve_launcher`; injected for
            tests).
        env: Environment used for declaration discovery when ``specs`` is ``None``.

    Returns:
        Zero or more findings — one per distinct missing launcher command, plus a single
        non-required degraded status if declaration discovery itself failed (a structured
        reason, never a silent swallow).
    """
    if specs is None:
        try:
            specs = discover_declared_mcp_servers(env=env)
        except Exception as exc:  # noqa: BLE001 - surfaced as a structured degraded row
            return [
                IntegrationStatus(
                    name="mcp_launchers",
                    state=IntegrationState.DEGRADED,
                    summary=f"Could not discover declared MCP servers to check launchers: {exc}",
                    config_source="plugins+mcp.yaml",
                    next_action=(
                        "Inspect installed plugins (clio-agent plugin list) and mcp.yaml; "
                        "MCP launcher provisioning was "
                        "not verified."
                    ),
                    required=False,
                )
            ]

    if which is None:
        from clio_agent.runtime.managed_launchers import resolve_launcher  # noqa: PLC0415

        which = resolve_launcher
    findings: list[IntegrationStatus] = []
    seen_commands: set[str] = set()
    for spec in specs.values():
        if spec.transport != "stdio" or not spec.command:
            continue
        # A spec that already failed to parse is surfaced by its own validation errors;
        # its command is not a real launcher to probe.
        if spec.validation_errors:
            continue
        if spec.command in seen_commands:
            continue
        if which(spec.command) is not None:
            continue
        # The desktop's portable runtime deliberately launches a small set of
        # preinstalled MCPs through its bundled interpreter instead of placing
        # synthetic console scripts on the host PATH.  The real spawn path in
        # ``mcp_config.transport_for`` resolves the same adapter here; treating
        # it as missing makes a healthy, connected desktop service paint the
        # whole Infrastructure view red.
        if bundled_module_launcher(spec.command, spec.args) is not None:
            continue
        seen_commands.add(spec.command)
        # Every installed plugin's servers are declared, but a plugin's server only
        # runs for sessions whose agent carries that plugin: its missing launcher
        # degrades those sessions, not the whole service. mcp.yaml servers load
        # for every session, so theirs stays required.
        plugin = spec.source.removeprefix("plugin:") if spec.source.startswith("plugin:") else ""
        details: dict[str, object] = {"reason": "mcp_launcher_missing", "command": spec.command}
        if spec.command == _CLIO_KIT_LAUNCHER:
            details["install_command"] = CLIO_KIT_INSTALL_COMMAND
        findings.append(
            IntegrationStatus(
                name=f"mcp_launcher:{spec.command}",
                state=IntegrationState.DEGRADED if plugin else IntegrationState.UNAVAILABLE,
                summary=(
                    f"MCP launcher {spec.command!r} is declared but not found on PATH; "
                    + (
                        f"plugin {plugin!r}'s stdio MCP server(s) using it cannot spawn "
                        "in sessions whose agent carries that plugin."
                        if plugin
                        else "the stdio MCP server(s) using it cannot spawn."
                    )
                ),
                config_source=spec.source or "plugins+mcp.yaml",
                next_action=_remediation_for(spec.command),
                details=details,
                fallback="none",
                required=not plugin,
            )
        )
    return findings


def probe_mcp_yaml_declarations(
    *, env: Mapping[str, str] | None = None, discovered: bool = False
) -> list[IntegrationStatus]:
    """Report a structured finding for every unreadable/malformed ``mcp.yaml`` file (#1201).

    ``mcp_config.py::_read_mcp_yaml`` raises a typed ``MCPConfigError`` on a
    genuine read/parse failure; ``load_mcp_servers`` (called below, via
    :func:`discover_declared_mcp_servers`) catches it per-file and degrades to
    a loud ``logger.warning`` rather than crash boot (RULE 2) -- but a log
    line alone is invisible here. This surfaces the SAME degradation as a
    typed doctor row instead, so a config typo does not silently look like
    "no servers declared" to anyone checking ``clio doctor``.

    Args:
        env: Environment used for declaration discovery (defaults to the
            process environment).
        discovered: True when the caller already ran discovery in this collection
            (:func:`probe_mcp_launchers` does), so the unreadable-file snapshot is
            current and a second full plugin scan per health call is skipped.

    Returns:
        Zero or more findings -- one per unreadable file.
    """
    from clio_agent.tools.mcp_config import unreadable_mcp_yaml_snapshot

    if not discovered:
        discover_declared_mcp_servers(env=env)
    return [
        IntegrationStatus(
            name=f"mcp_yaml:{Path(row['path']).name}",
            state=IntegrationState.DEGRADED,
            summary=f"mcp.yaml declaration file unreadable: {row['error']}",
            config_source=row["path"],
            next_action="Fix the YAML syntax (or file permissions) at the path above; the "
            "servers it would have declared are absent until then.",
            required=False,
        )
        for row in unreadable_mcp_yaml_snapshot()
    ]
