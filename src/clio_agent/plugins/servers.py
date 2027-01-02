"""Plugin MCP servers as gateway server sets.

A resolved agent's plugins declare MCP servers in ``mcp.json`` (Agent Plugins
1.0.0). The workspace fleet mounts them as one *server set*: a deterministic
key over the declarations, so every session with the same servers shares the
mounted namespaces and a second set merges into the resident fleet.

Placeholders follow the specification: ``${PLUGIN_ROOT}`` and ``${PLUGIN_DATA}``
are expanded in ``args``, ``env`` and ``cwd``, and both are set in the server's
environment. CLIO starts stdio servers in the session workspace (its write
confinement boundary) rather than the plugin root; ``PLUGIN_ROOT`` still names
the plugin's own files.

Any other ``${NAME}`` of a plugin's configuration is a secret or a setting the plugin
declares. The declaration names them (:data:`OWNER_KEY`), and
:mod:`clio_agent.plugins.server_variables` finds their values when the server starts, never
in CLIO's own environment. A saved connection (``clio-connection``) is the person's own
configuration and follows the rules of their ``mcp.yaml``.

CLIO also supplies values a server can only get from the running client:
``${CLIO_PROVENANCE_CONFIG}`` is a CLIO YAML file with the effective
provenance configuration, for servers that query the stores CLIO writes. It is
materialized only when a declaration references it; an unsupplied reference is
left in place so the expansion of ``${NAME}`` reports it as unset.
``${CLIO_SOURCE_RANGE_ORIGIN}`` is the loopback URL prefix under which CLIO serves
byte ranges of linked-source files (``connected_data_open`` with ``range``), so a
server accepts those URLs and no other remote address.
``${CLIO_SAVED_SSH_CONFIG}`` is an OpenSSH config file of the SSH hosts saved in this
CLIO (:mod:`clio_agent.gact.infrastructure.saved_ssh_config`): one ``Host`` block
each, with ``HostName``, ``User`` and ``Port``, and no secrets. Write it as
``${CLIO_SAVED_SSH_CONFIG:-}`` so a host without the file expands it to empty.
``${CLIO_SSH_AGENT:-}`` and ``${CLIO_KERBEROS_TICKET:-}`` let a server sign in to other
machines as the person (:data:`IDENTITY_VARIABLES`): ``"SSH_AUTH_SOCK": "${CLIO_SSH_AGENT:-}"``
and ``"KRB5CCNAME": "${CLIO_KERBEROS_TICKET:-}"``. The plugin's card says so. Where the person
has none, the variable is not set. A server that names the first also reads the keys in
``~/.ssh``, which a person without an agent signs in with; no other plugin's server does.

A saved connector connection (a ``clio-connection`` row whose connection has a
``connector``) is filled per conversation: ``connector_values`` is that
conversation's checked overlay (:mod:`clio_agent.connectors.overlay`), laid over
the person's defaults. The set's key then carries a variant
(:data:`VARIANT_MARK` plus the overlay's digest), so the workspace fleet keys a
conversation with its own values apart (``tools.fleet_key``), while every
conversation with none shares the plain fleet (CV-D3).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

from clio_agent.plugins.server_limits import gateway_limits
from clio_agent.run_secrets import RUN_KEY

PROVENANCE_CONFIG_VAR = "CLIO_PROVENANCE_CONFIG"
RANGE_ORIGIN_VAR = "CLIO_SOURCE_RANGE_ORIGIN"
SAVED_SSH_CONFIG_VAR = "CLIO_SAVED_SSH_CONFIG"
THEME_FILE_VAR = "CLIO_THEME_FILE"


class Identity(StrEnum):
    """What of the person's a server can sign in as them with, on other machines."""

    #: Their SSH keys: their agent, which holds the unlocked ones, and ``~/.ssh``.
    ssh_agent = "ssh_agent"
    #: Their Kerberos ticket.
    kerberos = "kerberos"


#: The variable that gives each to a server which names it, and where this process has it.
#: They are filled when the server starts (``tools.mcp_config.expand_env``).
IDENTITY_VARIABLES: Mapping[str, tuple[Identity, str]] = {
    "CLIO_SSH_AGENT": (Identity.ssh_agent, "SSH_AUTH_SOCK"),
    "CLIO_KERBEROS_TICKET": (Identity.kerberos, "KRB5CCNAME"),
}
#: The values CLIO works out for the servers that name them (``supplied_server_values``).
CLIO_SUPPLIED_VARIABLES = (
    PROVENANCE_CONFIG_VAR,
    RANGE_ORIGIN_VAR,
    SAVED_SSH_CONFIG_VAR,
    THEME_FILE_VAR,
)
_SUPPLIED = re.compile(r"\$\{(" + "|".join(CLIO_SUPPLIED_VARIABLES) + r")(?::-[^}]*)?\}")

_TICKET = re.compile(r"\$\{CLIO_KERBEROS_TICKET(?::-[^}]*)?\}")

_LOCK = threading.Lock()
_SETS: dict[str, dict[str, dict[str, dict[str, Any]]]] = {}
#: The key of a server's row and of its gateway declaration that says whose names it has
#: (:mod:`.server_variables`).
OWNER_KEY = "plugin_variables"

#: The key of a gateway declaration that lists the closed folders its server reads: its plugin's
#: data, which it also writes, and stored secrets (:mod:`clio_agent.runtime.clear_secrets`).
#: CLIO alone writes it: one in a file is dropped.
HANDED_KEY = "handed_folders"

#: The key of a gateway declaration that says whose npm packages its Node.js program imports.
NPM_KEY = "plugin_npm"

#: The marker between a server set's hash and its connector-values variant.
VARIANT_MARK = "~cv-"
#: ``{variant: {connector id: {need: value}}}``: the overlay each variant was minted from.
_VARIANTS: dict[str, dict[str, dict[str, str]]] = {}


#: ``{variant: token}``: whose secrets the servers of each variant start with, if any.
_VARIANT_RUNS: dict[str, str] = {}


class ConnectionUnavailable(ValueError):
    """A portable plugin references a connection not configured on this host."""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(
            f"Add the saved MCP connection {name!r} in Extensions before using this plugin"
        )


def plugin_data_dir(plugin_id: str) -> Path:
    """The persistent ``PLUGIN_DATA`` folder of one installed plugin."""

    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415

    path = plugin_store_root() / "data" / plugin_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def references_variable(value: Any, name: str) -> bool:
    """True when ``value`` (any nesting of str/list/mapping) references ``${name}``."""

    if isinstance(value, str):
        return any(match.group(1) == name for match in _SUPPLIED.finditer(value))
    if isinstance(value, Mapping):
        return any(references_variable(item, name) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(references_variable(item, name) for item in value)
    return False


#: ``${PLUGIN_ROOT}`` / ``${PLUGIN_DATA}``, also with a ``:-default`` the plugin's own value
#: replaces: a connector entry writes ``${PLUGIN_DATA:-}`` so that outside a plugin (its
#: Extensions probe) the generic expansion takes the default instead of failing as unset.
_PLUGIN_PATHS = re.compile(r"\$\{(PLUGIN_ROOT|PLUGIN_DATA)(?::-[^}]*)?\}")


def _expand(
    value: str,
    root: str,
    data: str,
    supplied: Mapping[str, str],
    accounts: Mapping[str, str] | None = None,
) -> str:
    paths = {"PLUGIN_ROOT": root, "PLUGIN_DATA": data}
    value = _PLUGIN_PATHS.sub(lambda match: paths[match.group(1)], value)
    if accounts:
        value = _ACCOUNT_FILES.sub(
            lambda match: accounts.get(match.group(1), match.group(0)), value
        )
    return _SUPPLIED.sub(lambda match: supplied.get(match.group(1), match.group(0)), value)


#: ``${CLIO_ACCOUNT_<PROVIDER>_FILE}``: the grant file of an account the plugin declares (HS4).
_ACCOUNT_FILES = re.compile(r"\$\{(CLIO_ACCOUNT_[A-Z0-9_]+_FILE)(?::-[^}]*)?\}")


def _account_files(plugin: str, host: Mapping[str, Any]) -> dict[str, str]:
    """``CLIO_ACCOUNT_<PROVIDER>_FILE -> path`` for each account ``host`` declares."""

    from clio_agent.plugins.account_grants import grant_path  # noqa: PLC0415
    from clio_agent.plugins.host_semantics import account_variable  # noqa: PLC0415

    return {
        account_variable(str(row["provider"])): str(grant_path(plugin, str(row["provider"])))
        for row in host.get("accounts") or []
    }


def _handed(
    plugin: str,
    data: str,
    accounts: Mapping[str, str],
    spec: Mapping[str, Any],
    supplied: Mapping[str, str],
) -> list[str]:
    """The closed folders one server reads: its plugin's ``data``, its plugin's accounts, which
    must be there when it starts for its fence to open it, the settings of the provenance
    databases, for a server that is given CLIO's provenance configuration, and the person's SSH
    keys or Kerberos ticket, for one that says it signs in with them."""

    from clio_agent.plugins.server_variables import identities_of  # noqa: PLC0415 - cycle
    from clio_agent.runtime.clear_secrets import (  # noqa: PLC0415
        plugin_folder,
        plugin_folders_root,
        private_folder,
    )
    from clio_agent.runtime.kept_copies import copy_for  # noqa: PLC0415
    from clio_agent.runtime.sign_ins import kerberos_tickets, ssh_sign_ins  # noqa: PLC0415

    folders = [data]
    if accounts:
        private_folder(plugin_folders_root())
        folders.append(str(private_folder(plugin_folder(plugin))))
    if PROVENANCE_CONFIG_VAR in supplied and references_variable(spec, PROVENANCE_CONFIG_VAR):
        document = yaml.safe_load(Path(supplied[PROVENANCE_CONFIG_VAR]).read_text("utf-8"))
        store = document["provenance"]["agentic"].get("flowcept") or {}
        if settings := store.get("settings_path"):
            folders.append(str(Path(settings).parent))
    if Identity.ssh_agent in identities_of(spec):
        folders += map(str, ssh_sign_ins())
    if Identity.kerberos in identities_of(spec):
        copy = copy_for(plugin)
        folders += map(str, (copy.parent,) if copy is not None else kerberos_tickets())
    return folders


def _with_ticket_copy(plugin: str, env: dict[str, str]) -> dict[str, str]:
    """``env`` with the copy of the person's ticket where it names theirs, for a server that
    reads one (:mod:`clio_agent.runtime.kept_copies`)."""

    from clio_agent.runtime.kept_copies import copy_for  # noqa: PLC0415 - cycle

    if not any(_TICKET.search(value) for value in env.values()):
        return env
    copy = copy_for(plugin)
    if copy is None:
        return env
    return {key: _TICKET.sub(f"FILE:{copy}", value) for key, value in env.items()}


def _variables_owner(row: Mapping[str, Any], plugin: str) -> dict[str, Any]:
    """Whose names the server's ``${NAME}`` are, so that nothing else fills one. A row pinned
    by an earlier CLIO does not say, and its server gets no value."""

    return {"plugin": plugin, **(row.get(OWNER_KEY) or {})}


def server_declarations(
    mcp_servers: Mapping[str, Mapping[str, Any]],
    supplied: Mapping[str, str] | None = None,
    *,
    connections: Mapping[str, Mapping[str, Any]] | None = None,
    connector_values: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Gateway declarations for a resolution's ``mcp_servers``, grouped by plugin.

    ``supplied`` carries the CLIO-supplied values the declarations reference;
    ``connector_values`` one conversation's own connector values (checked).
    """

    values = dict(supplied or {})
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for name, row in sorted(mcp_servers.items()):
        spec = dict(row["spec"])
        if spec.get("type") == "clio-connection":
            connection = str(spec["connection"])
            saved = (connections or {}).get(connection)
            if saved is None:
                raise ConnectionUnavailable(connection)
            spec = dict(saved)
            if spec.get("connector"):
                from clio_agent.connectors.materialize import fill_declaration  # noqa: PLC0415

                overlay = (connector_values or {}).get(str(spec["connector"]))
                spec = fill_declaration(spec, overlay, from_entry=True)
        root = str(row["root"])
        owner = str(row["plugin"])
        # A script's plugin may have the name of an installed one: its data is its own.
        data = str(plugin_data_dir(f"@script/{owner}" if row.get("from_script") else owner))
        extra = gateway_limits(row)
        if row["spec"].get("type") == "clio-connection":
            extra["saved_connection"] = connection
        else:
            extra[OWNER_KEY] = _variables_owner(row, owner)
        if row.get("from_script"):
            extra["from_script"] = True
        if spec.get("type") == "stdio" or spec.get("command"):
            if row.get(NPM_KEY):
                extra[NPM_KEY] = row[NPM_KEY]
            accounts = _account_files(str(row["plugin"]), row.get("host") or {})
            env = {
                key: _expand(str(value), root, data, values, accounts)
                for key, value in (spec.get("env") or {}).items()
            }
            env.update({"PLUGIN_ROOT": root, "PLUGIN_DATA": data})
            env.update(accounts)
            extra[HANDED_KEY] = _handed(str(row["plugin"]), data, accounts, spec, values)
            env = _with_ticket_copy(owner, env)
            env.update(
                {key: value for key, value in values.items() if references_variable(spec, key)}
            )
            out.setdefault(str(row["plugin"]), {})[name] = {
                "command": str(spec["command"]).replace("./", root.rstrip("/") + "/", 1)
                if str(spec["command"]).startswith("./")
                else str(spec["command"]),
                "args": [
                    _expand(str(arg), root, data, values, accounts)
                    for arg in spec.get("args") or []
                ],
                "env": env,
                **({"connector": spec["connector"]} if spec.get("connector") else {}),
                **extra,
            }
        else:
            out.setdefault(str(row["plugin"]), {})[name] = {
                "type": spec.get("type") or spec.get("transport") or "http",
                "url": spec["url"],
                "headers": dict(spec.get("headers") or {}),
                **({"auth": spec["auth"]} if spec.get("auth") else {}),
                **({"connector": spec["connector"]} if spec.get("connector") else {}),
                **extra,
            }
    return out


def register_server_set(
    mcp_servers: Mapping[str, Mapping[str, Any]],
    supplied: Mapping[str, str] | None = None,
    *,
    connections: Mapping[str, Mapping[str, Any]] | None = None,
    connector_values: Mapping[str, Mapping[str, str]] | None = None,
    run_token: str = "",
) -> str:
    """Register a resolution's servers; return the set key ("" for none).

    ``run_token`` names the secrets a script gave this conversation
    (:mod:`clio_agent.run_secrets`). Its servers are then its own: they start with those
    values, so no other conversation may share them.
    """

    from clio_agent.connectors.overlay import digest  # noqa: PLC0415

    if not mcp_servers:
        return ""
    from clio_agent.plugins.host_semantics import remember  # noqa: PLC0415
    from clio_agent.tools import declared_timeouts  # noqa: PLC0415

    remember(mcp_servers)
    declared_timeouts.remember(mcp_servers)
    declarations = server_declarations(
        mcp_servers, supplied, connections=connections, connector_values=connector_values
    )
    if run_token:
        for servers in declarations.values():
            for declaration in servers.values():
                declaration[RUN_KEY] = run_token
    blob = json.dumps(declarations, sort_keys=True, separators=(",", ":"))
    key = "servers-" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
    # Every connector the conversation set values for, mounted here or not: a connector
    # turned on during a turn joins this fleet with them (connector discovery).
    overlay = {cid: dict(v) for cid, v in (connector_values or {}).items() if v}
    variant = digest({**overlay, **({RUN_KEY: {"token": run_token}} if run_token else {})})
    if variant:
        key += VARIANT_MARK + variant
    with _LOCK:
        _SETS[key] = declarations
        if variant:
            _VARIANTS[variant] = overlay
            _VARIANT_RUNS[variant] = run_token
    return key


def server_set_variant(key: str) -> str:
    """The connector-values variant a server-set key carries ("" for the plain fleet)."""

    return key.partition(VARIANT_MARK)[2] if key else ""


def variant_overlay(variant: str) -> dict[str, dict[str, str]]:
    """The conversation values a variant was minted from ({} for the plain fleet)."""

    with _LOCK:
        return {cid: dict(values) for cid, values in _VARIANTS.get(variant, {}).items()}


def variant_run(variant: str) -> str:
    """The :mod:`~clio_agent.run_secrets` token of a variant ("" when it has none)."""

    with _LOCK:
        return _VARIANT_RUNS.get(variant, "")


def server_set_declarations(key: str) -> dict[str, dict[str, dict[str, Any]]]:
    """The ``{plugin: {server: declaration}}`` registered under ``key`` ({} for none)."""

    if not key:
        return {}
    with _LOCK:
        declarations = _SETS.get(key)
    if declarations is None:
        raise KeyError(f"MCP server set {key!r} is not registered in this process")
    return dict(declarations)
