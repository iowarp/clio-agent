"""Standard MCP server declarations — low-friction, human-writable.

clio-agent core does not hardcode domain tool servers. Domain/case tools are
ordinary MCP servers, consumed like any installable MCP. A plugin declares the
servers it needs in its ``mcp.json`` (Agent Plugins 1.0.0, see
``clio_agent.plugins.servers``); a person declares their own in ``mcp.yaml``, as
a simple ``name: <command-or-url>`` map — no JSON, no nested objects required:

    mcp_servers:
      files: npx -y @modelcontextprotocol/server-filesystem /data
      weather: uvx weather-mcp serve
      notion: https://mcp.notion.com/mcp

The value is either a **command string** (split into command + args, by Windows
rules on Windows and POSIX shell rules elsewhere; stdio) or an **http(s) URL**. ``${VAR}`` / ``${VAR:-default}`` expansion is supported.
For the rare case that needs env vars, headers, or OAuth, a mapping value is
also accepted (``{command, args, env}`` or ``{url, headers, auth}``), but the string form is
the documented, default surface.

Scopes: workspace ``mcp.yaml`` (once trusted) > user config, beside the session's plugin
servers, whose names stay theirs (``mcp_person_precedence``). Built-ins are core's.

Parsing only; ``transport_for`` turns a spec into a transport ``execution.py`` accepts.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

import yaml

from clio_agent import run_secrets
from clio_agent.connectors.materialize import connector_spec, fill_declaration
from clio_agent.errors import MCP_YAML_DECLARATION_UNREADABLE
from clio_agent.plugins import server_variables
from clio_agent.plugins.server_limits import with_limits
from clio_agent.plugins.server_variables import identities_of
from clio_agent.plugins.servers import HANDED_KEY, IDENTITY_VARIABLES, NPM_KEY, OWNER_KEY
from clio_agent.tools import desktop_mcp_runtime as dmr
from clio_agent.tools.mcp_cache import _mcp_uv_cache_dir
from clio_agent.tools.mcp_command_line import split_command
from clio_agent.tools.mcp_config_values import optional_int
from clio_agent.tools.mcp_environment import stdio_environment
from clio_agent.tools.mcp_person_precedence import merge_person_specs
from clio_agent.tools.mcp_secrets import fill_spec as fill_secrets
from clio_agent.tools.workspace_mcp_trust import workspace_mcp_trusted

if TYPE_CHECKING:
    from mcp.client.auth.oauth2 import TokenStorage
    from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

logger = logging.getLogger(__name__)

__all__ = [
    "MCPAuthConfig",
    "MCPServerSpec",
    "MCPConfigError",
    "LauncherNotFound",
    "MCPSpawnError",
    "BUILTIN_SERVER_NAMES",
    "expand_env",
    "spec_from_declaration",
    "specs_from_mapping",
    "read_mcp_document",
    "load_mcp_servers",
    "transport_for",
    "transport_from_spec",
    "MCPTransportError",
    "unreadable_mcp_yaml_snapshot",
]

# Built-in defaults, in lockstep with ``tools.gateway._mount_builtins``: a name listed but not
# mounted is silently un-mountable as a user server (the phantom ``"web"`` bug).
BUILTIN_SERVER_NAMES = frozenset({"fs", "shell", "web", "literature"})

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:-([^}]*))?\}")
_URL_PREFIXES = ("http://", "https://")

# A server name becomes the tool-namespace prefix, and ``tools.gateway._namespace_of``
# derives that namespace by splitting a namespaced tool name on the FIRST ``_``. A
# name containing ``_`` (or any char outside ``[a-z0-9-]``) therefore yields a wrong
# namespace (``my_server`` -> ``my``) and misclassifies its tools. Validate at
# declaration so the break surfaces as a structured spec error, not a silent
# downstream mis-namespacing.
_VALID_SERVER_NAME = re.compile(r"^[a-z0-9-]+$")


def _validate_server_name(name: str) -> str | None:
    """Return a structured error string if ``name`` is not a legal MCP server name."""
    if not name:
        return "MCP server name must be non-empty"
    if not _VALID_SERVER_NAME.match(name):
        return (
            f"invalid MCP server name {name!r}: names must match [a-z0-9-] with no "
            "'_' (underscore delimits the tool namespace; see "
            "tools.gateway._namespace_of)"
        )
    return None


class MCPConfigError(ValueError):
    """A declaration could not be parsed (recorded on the spec, not raised)."""


class MCPTransportError(ValueError):
    """A raw ``{transport, command, args, url}`` dict spec cannot become a transport.

    Raised by :func:`transport_from_spec` when the stored spec of a REST-installed
    MCP server is unusable: a stdio spec with no ``command``, an
    http/streamable-http/sse spec with no ``url``, or an unknown ``transport`` value
    outside the single canonical accepted set ``{stdio, http, streamable-http,
    sse}``. Callers map it to a client-actionable 4xx (e.g. ``mcp_spec_invalid``)
    rather than letting a divergent inline branch 500 or silently drop the server.
    """


class MCPSpawnError(RuntimeError):
    """A stdio MCP server cannot be spawned — raised loudly, never swallowed.

    Raised by :func:`transport_for` at mount time when a precondition for spawning
    the subprocess is already known to be unmet: the launcher command is not on
    PATH, or the working directory does not exist. Surfacing this precise cause is
    the whole point. Otherwise the subprocess dies post-spawn with a bare
    ``No such file or directory (os error 2)``, the proxy connection drops,
    ``list_tools`` returns an empty namespace, and the expert fails three layers
    downstream as an opaque ``_UnsupportedSessionAgent`` / "tools unavailable" — the
    exact undiagnosable chain the gact-tui team hit on a default deployment.
    """


class LauncherNotFound(MCPSpawnError):
    """The declared launcher names no program: ``command`` is what the entry declares.

    Carries the command so the start failure is typed from the error itself
    (:mod:`clio_agent.tools.start_failure`), not from its text.
    """

    def __init__(self, message: str, *, command: str) -> None:
        super().__init__(message)
        self.command = command


@dataclass(frozen=True, repr=False)
class MCPAuthConfig:
    """Typed OAuth block for a remote MCP server.

    ``client_metadata`` and ``storage`` are the installed MCP SDK's
    :class:`OAuthClientMetadata` and :class:`TokenStorage` contracts. Callback
    handlers are optional so a storage backend with a refresh token can operate
    unattended; an initial authorization-code grant requires both handlers.
    """

    client_metadata: OAuthClientMetadata | Mapping[str, Any]
    storage: TokenStorage | None = None
    redirect_handler: Callable[[str], Awaitable[None]] | None = None
    callback_handler: Callable[[], Awaitable[AuthorizationCodeResult]] | None = None
    client_metadata_url: str | None = None
    require_existing_tokens: bool = False
    connection_id: str | None = None

    def __repr__(self) -> str:
        """Return a representation that can never disclose OAuth credentials."""
        return "MCPAuthConfig(<redacted>)"


@dataclass(frozen=True)
class MCPServerSpec:
    """A normalized, transport-agnostic MCP server declaration."""

    name: str
    transport: Literal["stdio", "http"]
    command: str = ""
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict, repr=False)
    url: str = ""
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    auth: MCPAuthConfig | None = field(default=None, repr=False)
    legacy_sse: bool = False
    always_load: bool = False
    timeout_ms: int | None = None
    probe_timeout_retries: int | None = None
    source: str = ""
    validation_errors: tuple[str, ...] = ()
    #: Pre-expansion text for the three fields ``expand_env`` rewrites
    #: (``command``/``args``/``url``); ``tools.mcp_redaction`` serves it in their
    #: place. Empty on a spec built without expansion.
    declared: Mapping[str, Any] = field(default_factory=dict, repr=False)
    connector: str = ""  # the connector this connection was saved for
    saved_as: str = ""  # its name in the person's ``mcp.yaml``, where a plugin brings it along
    #: Takes the place of a session plugin's same-named server (``mcp_person_precedence``).
    replaces_plugin_server: bool = False
    #: The secrets its plugin declares that the person has not given: it does not start
    #: (``plugins.server_variables``).
    needs_secret: tuple[str, ...] = ()
    #: The plugin's own limits on this server (``plugins.server_limits``).
    offered_tools: tuple[str, ...] = ()
    #: The folders of stored secrets its fence opens to it alone (``servers.HANDED_KEY``).
    handed: tuple[str, ...] = ()
    #: Whose npm packages its program imports (``servers.NPM_KEY``); empty for none.
    npm: Mapping[str, Any] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        return not self.validation_errors


def expand_env(value: str, *, env: Mapping[str, str] | None = None) -> str:
    """Expand ``${VAR}`` and ``${VAR:-default}``; raise if a required var is unset.

    A variable of the process that is set to nothing counts as unset. In ``env`` it is a value.
    The person's SSH agent and Kerberos ticket (``servers.IDENTITY_VARIABLES``) are this
    process's, in either.
    """
    source = os.environ if env is None else env

    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        has_default = match.group(2) is not None
        default = match.group(3) if has_default else None
        if name in IDENTITY_VARIABLES:
            if held := os.environ.get(IDENTITY_VARIABLES[name][1]):
                return held
            logger.info("reason=person_identity_absent variable=%s", name)
        if name in source and (source[name] != "" or env is not None):
            return source[name]
        if has_default:
            return default or ""
        raise MCPConfigError(f"required environment variable ${{{name}}} is unset")

    return _ENV_PATTERN.sub(_sub, value)


def _expand_seq(values: Sequence[Any], *, env: Mapping[str, str] | None) -> tuple[str, ...]:
    return tuple(expand_env(str(v), env=env) for v in values)


def _expand_map(values: Mapping[str, Any], *, env: Mapping[str, str] | None) -> dict[str, str]:
    return {str(k): expand_env(str(v), env=env) for k, v in values.items()}


_OAUTH_AUTH_FIELDS = frozenset(
    {
        "type",
        "client_metadata",
        "storage",
        "redirect_handler",
        "callback_handler",
        "client_metadata_url",
        "require_existing_tokens",
        "connection_id",
    }
)


def _oauth_config_from_value(value: Any) -> MCPAuthConfig | None:
    """Normalize a typed/runtime OAuth block without echoing credential values."""
    if value is None:
        return None
    if isinstance(value, MCPAuthConfig):
        return value
    if not isinstance(value, Mapping):
        raise MCPTransportError("MCP HTTP 'auth' must be a typed OAuth block or mapping")
    unexpected = sorted(str(key) for key in value if key not in _OAUTH_AUTH_FIELDS)
    if unexpected:
        raise MCPTransportError(f"unsupported MCP OAuth field(s): {', '.join(unexpected)}")
    if str(value.get("type") or "").strip().lower() != "oauth":
        raise MCPTransportError("MCP HTTP auth block requires type='oauth'")
    metadata = value.get("client_metadata")
    if metadata is None:
        raise MCPTransportError("MCP OAuth auth block requires 'client_metadata'")
    storage = value.get("storage")
    if storage is not None and not all(
        callable(getattr(storage, method, None))
        for method in ("get_tokens", "set_tokens", "get_client_info", "set_client_info")
    ):
        raise MCPTransportError("MCP OAuth 'storage' must implement the SDK TokenStorage protocol")
    redirect_handler = value.get("redirect_handler")
    if redirect_handler is not None and not callable(redirect_handler):
        raise MCPTransportError("MCP OAuth 'redirect_handler' must be callable")
    callback_handler = value.get("callback_handler")
    if callback_handler is not None and not callable(callback_handler):
        raise MCPTransportError("MCP OAuth 'callback_handler' must be callable")
    client_metadata_url = value.get("client_metadata_url")
    if client_metadata_url is not None and not isinstance(client_metadata_url, str):
        raise MCPTransportError("MCP OAuth 'client_metadata_url' must be a string")
    require_existing = value.get("require_existing_tokens", False)
    connection_id = value.get("connection_id")
    if connection_id is not None and (not isinstance(connection_id, str) or not connection_id):
        raise MCPTransportError("MCP OAuth 'connection_id' must be a non-empty string")
    if not isinstance(require_existing, bool):
        raise MCPTransportError("MCP OAuth 'require_existing_tokens' must be a boolean")
    return MCPAuthConfig(
        client_metadata=metadata,
        storage=storage,
        redirect_handler=cast("Callable[[str], Awaitable[None]] | None", redirect_handler),
        callback_handler=cast(
            "Callable[[], Awaitable[AuthorizationCodeResult]] | None", callback_handler
        ),
        client_metadata_url=client_metadata_url,
        require_existing_tokens=require_existing,
        connection_id=connection_id,
    )


def _spec_from_string(
    name: str, value: str, *, source: str, env: Mapping[str, str] | None
) -> MCPServerSpec:
    """The default form: a command string (stdio) or an http(s) URL."""
    errors: list[str] = []
    try:
        text = expand_env(value, env=env).strip()
    except MCPConfigError as exc:
        return MCPServerSpec(
            name=name, transport="stdio", source=source, validation_errors=(str(exc),)
        )

    declared_parts = split_command(value.strip())  # pre-expansion, split the SAME way
    if text.startswith(_URL_PREFIXES):
        return MCPServerSpec(
            name=name, transport="http", url=text, source=source, declared={"url": value.strip()}
        )

    parts = split_command(text)
    if not parts:
        errors.append("empty MCP command/url declaration")
        return MCPServerSpec(
            name=name, transport="stdio", source=source, validation_errors=tuple(errors)
        )
    return MCPServerSpec(
        name=name,
        transport="stdio",
        command=parts[0],
        args=tuple(parts[1:]),
        source=source,
        declared={
            "command": declared_parts[0] if declared_parts else "",
            "args": tuple(declared_parts[1:]),
        },
    )


def _spec_from_mapping(
    name: str, entry: Mapping[str, Any], *, source: str, env: Mapping[str, str] | None
) -> MCPServerSpec:
    """Advanced form (only when env/headers/auth/timeout are needed)."""
    errors: list[str] = []
    declared = str(entry.get("type") or entry.get("transport") or "").strip().lower()
    if declared and declared not in _CANONICAL_TRANSPORTS:
        errors.append(f"unknown MCP transport {declared!r}")
    has_command = bool(entry.get("command"))
    has_url = bool(entry.get("url"))
    transport: Literal["stdio", "http"] = (
        "http"
        if declared in {"http", "streamable-http", "sse"}
        or (not declared and has_url and not has_command)
        else "stdio"
    )

    command = ""
    args: tuple[str, ...] = ()
    env_map: dict[str, str] = {}
    url = ""
    headers: dict[str, str] = {}
    auth: MCPAuthConfig | None = None
    declared_text: dict[str, Any] = {}  # pre-expansion text, for redaction
    try:
        if transport == "stdio":
            declared_text["command"] = str(entry.get("command", "")).strip()
            command = expand_env(str(entry.get("command", "")), env=env).strip()
            if not command:
                errors.append("stdio MCP server requires a 'command'")
            raw_args = entry.get("args") or []
            if isinstance(raw_args, str):
                raw_args = split_command(raw_args)
            elif not isinstance(raw_args, Sequence):
                errors.append("'args' must be a list or string")
                raw_args = []
            declared_text["args"] = tuple(str(value) for value in raw_args)
            args = _expand_seq(raw_args, env=env)
            raw_env = entry.get("env") or {}
            if not isinstance(raw_env, Mapping):
                errors.append("'env' must be a mapping")
                raw_env = {}
            env_map = _expand_map(raw_env, env=env)
            for key, value in raw_env.items():  # an empty KRB5CCNAME is no ticket cache
                if not env_map[str(key)] and identities_of({"env": str(value)}):
                    del env_map[str(key)]
        else:
            declared_text["url"] = str(entry.get("url", "")).strip()
            url = expand_env(str(entry.get("url", "")), env=env).strip()
            if not url:
                errors.append("http MCP server requires a 'url'")
            raw_headers = entry.get("headers") or {}
            if not isinstance(raw_headers, Mapping):
                errors.append("'headers' must be a mapping")
                raw_headers = {}
            headers = _expand_map(raw_headers, env=env)
            try:
                auth = _oauth_config_from_value(entry.get("auth"))
            except MCPTransportError as exc:
                errors.append(str(exc))
    except MCPConfigError as exc:
        errors.append(str(exc))

    timeout_ms = optional_int(entry, "timeout", errors, minimum=0, unit=" (milliseconds)")
    probe_timeout_retries = optional_int(entry, "probe_timeout_retries", errors, minimum=0)

    return MCPServerSpec(
        name=name,
        transport=transport,
        command=command,
        args=args,
        env=env_map,
        url=url,
        headers=headers,
        auth=auth,
        legacy_sse=declared == "sse",
        always_load=bool(entry.get("alwaysLoad") or entry.get("always_load") or False),
        timeout_ms=timeout_ms,
        probe_timeout_retries=probe_timeout_retries,
        source=source,
        validation_errors=tuple(errors),
        declared=declared_text,
        replaces_plugin_server=entry.get("replaces_plugin_server") is True,
    )


def spec_from_declaration(
    name: str,
    value: Any,
    *,
    source: str = "",
    env: Mapping[str, str] | None = None,
) -> MCPServerSpec:
    """Normalize one ``mcp_servers`` value (string command/url, or mapping).

    ``${VAR}`` in what the person wrote comes from this process's environment (or ``env``).
    In a plugin's it is one of the secrets and settings that plugin declares, and nothing
    else (``servers.OWNER_KEY`` in the declaration names them). A server of a script's
    conversation starts with what the script gave (``run_secrets.RUN_KEY``).
    """
    fields = value if isinstance(value, Mapping) else {}
    run = str(fields.get(run_secrets.RUN_KEY) or "")
    owner = fields.get(OWNER_KEY)
    lacking: tuple[str, ...] = ()
    if owner is not None:
        found = server_variables.values(owner, run=run)
        env, lacking = found.given, found.lacking
    if isinstance(value, Mapping) and value.get("connector"):  # needs left unfilled (CV-D2)
        value = fill_declaration(value)
    if isinstance(value, str):
        spec = _spec_from_string(name, value, source=source, env=env)
    elif isinstance(value, Mapping):
        spec = _spec_from_mapping(name, value, source=source, env=env)
    else:
        spec = MCPServerSpec(
            name=name,
            transport="stdio",
            source=source,
            validation_errors=(
                f"unsupported mcp_servers value for {name!r}: {type(value).__name__}",
            ),
        )
    if isinstance(value, Mapping) and value.get("connector"):  # its secrets (CN8)
        spec = connector_spec(spec, str(value["connector"]), run)
    elif owner is None and (spec.env or spec.headers):  # ``${secret.<key>}`` references
        spec = fill_secrets(str(fields.get("saved_connection") or name), spec)
    if fields.get("saved_connection"):
        spec = replace(spec, saved_as=str(fields["saved_connection"]))
    if owner is not None and lacking:
        why = server_variables.needs_secret_message(str(owner["plugin"]), lacking)
        spec = replace(spec, needs_secret=lacking, validation_errors=(why,))
    spec = with_limits(spec, value)
    if handed := fields.get(HANDED_KEY):
        spec = replace(spec, handed=tuple(handed))
    if npm := fields.get(NPM_KEY):
        spec = replace(spec, npm=dict(npm))
    name_error = _validate_server_name(name)
    if name_error:
        spec = replace(spec, validation_errors=(name_error, *spec.validation_errors))
    return spec


def specs_from_mapping(
    servers: Mapping[str, Any],
    *,
    source: str,
    env: Mapping[str, str] | None = None,
) -> dict[str, MCPServerSpec]:
    """Build specs from a ``name -> declaration`` mapping (e.g. a plugin's servers)."""
    return {
        str(name): spec_from_declaration(str(name), value, source=source, env=env)
        for name, value in servers.items()
    }


def read_mcp_document(path: Path) -> dict[str, Any]:
    """Read a complete MCP mapping without disclosing YAML excerpts in diagnostics."""
    if not path.is_file():
        return {}
    try:
        loader = yaml.SafeLoader(path.read_text(encoding="utf-8"))
        try:
            # Only an omitted root (e.g. bare "---") has a zero-width scalar.
            node = loader.get_single_node()
            if node is None or (
                isinstance(node, yaml.ScalarNode) and node.start_mark.index == node.end_mark.index
            ):
                return {}
            data = loader.construct_document(node)
        finally:
            loader.dispose()
    except UnicodeDecodeError:
        raise MCPConfigError("mcp.yaml is not valid UTF-8.") from None
    except OSError as exc:
        raise MCPConfigError(f"Could not read mcp.yaml ({type(exc).__name__}).") from None
    except (yaml.YAMLError, ValueError, OverflowError):
        raise MCPConfigError("mcp.yaml is not valid YAML.") from None
    if not isinstance(data, Mapping):
        raise MCPConfigError("mcp.yaml must contain a YAML mapping.")
    servers = data.get("mcp_servers")
    if servers is not None and not isinstance(servers, Mapping):
        raise MCPConfigError("mcp.yaml mcp_servers must be a mapping.")
    return dict(data)


def _read_mcp_yaml(path: Path) -> dict[str, Any]:
    """Read one scope's servers; the merge reports and skips malformed files."""
    servers = read_mcp_document(path).get("mcp_servers")
    return {str(k): v for k, v in servers.items()} if servers is not None else {}


#: #1201: paths that failed to read/parse during the LAST load_mcp_servers()
#: call -- a snapshot (reset+repopulated each call), not an append-forever
#: ring: doctor wants "is this a problem RIGHT NOW", not history. logger.
#: warning alone (the #1201 first-pass fix) is invisible to
#: runtime/mcp_launcher.py's doctor sub-check; this is the queryable surface
#: it reads instead (see probe_mcp_yaml_declarations).
_UNREADABLE_MCP_YAML: list[dict[str, str]] = []
_UNREADABLE_MCP_YAML_LOCK = threading.Lock()


def unreadable_mcp_yaml_snapshot() -> list[dict[str, str]]:
    """Return ``{"path": ..., "error": ...}`` rows from the last :func:`load_mcp_servers`."""

    with _UNREADABLE_MCP_YAML_LOCK:
        return list(_UNREADABLE_MCP_YAML)


def load_mcp_servers(
    *,
    home: Path | None = None,
    cwd: str | Path | None = None,
    plugin_servers: Mapping[str, Mapping[str, Any]] = (),  # type: ignore[assignment]
    env: Mapping[str, str] | None = None,
    taken: list[dict[str, str]] | None = None,
) -> dict[str, MCPServerSpec]:
    """Discover + merge declared MCP servers across all scopes.

    Precedence (highest wins, merged whole by name): a trusted workspace
    ``<cwd>/.clio/mcp.yaml`` > user ``<config>/clio-agent/mcp.yaml``, beside the session's
    plugin servers (``plugin_servers`` = ``{plugin_id: {name: declaration}}``), whose names
    stay theirs (``mcp_person_precedence``; left-out entries go to ``taken``). Built-in
    ``fs``/``shell`` are provided by core, not part of this map.
    """
    home = home or Path.home()
    cwd = cwd or Path.cwd()
    lookup = env if env is not None else os.environ
    merged: dict[str, MCPServerSpec] = {}
    with _UNREADABLE_MCP_YAML_LOCK:
        _UNREADABLE_MCP_YAML.clear()

    for plugin_id, servers in dict(plugin_servers).items():
        if isinstance(servers, Mapping):
            merged.update(specs_from_mapping(servers, source=f"plugin:{plugin_id}", env=env))
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    person: dict[str, MCPServerSpec] = {}
    user_mcp = paths.user_config_dir_for(home, lookup) / "mcp.yaml"
    _merge_mcp_yaml(person, user_mcp, source="user", env=env)
    workspace_mcp = paths.workspace_config_path(cwd, "mcp.yaml")
    if workspace_mcp_trusted(workspace_mcp, home=home, env=lookup):  # workspace_mcp_trust
        _merge_mcp_yaml(person, workspace_mcp, source="workspace", env=env)
    merge_person_specs(merged, person, {"user": user_mcp, "workspace": workspace_mcp}, taken)

    return {n: replace(s, name=n) for n, s in merged.items()}


def _merge_mcp_yaml(
    merged: dict[str, MCPServerSpec], path: Path, *, source: str, env: Mapping[str, str] | None
) -> None:
    """Merge one ``mcp.yaml`` file's servers into ``merged``; a malformed file
    logs a typed warning, records it (queryable via
    :func:`unreadable_mcp_yaml_snapshot`), and is skipped -- never raised (#1201)."""
    try:
        declared = _read_mcp_yaml(path)
    except MCPConfigError as exc:
        logger.warning(
            "mcp yaml declaration unreadable reason=%s path=%s error=%s",
            MCP_YAML_DECLARATION_UNREADABLE,
            path,
            exc,
        )
        with _UNREADABLE_MCP_YAML_LOCK:
            _UNREADABLE_MCP_YAML.append({"path": str(path), "error": str(exc)})
        return
    for name, value in declared.items():
        if isinstance(value, Mapping) and value.get("connection_only") is True:
            # Saved connection credentials are injected only by an enabled
            # plugin. They neither override that plugin nor mount globally.
            continue
        if isinstance(value, Mapping):  # a file names no plugin's secrets
            value = {k: row for k, row in value.items() if k not in (OWNER_KEY, HANDED_KEY)}
        merged[name] = spec_from_declaration(name, value, source=source, env=env)


def pdeathsig_wrapped_command(command: str, args: Sequence[str]) -> tuple[str, list[str]]:
    """Make an MCP stdio child die with the clio server, even on a hard kill.

    FastMCP / the mcp SDK spawn stdio MCP servers as plain subprocesses with no
    parent-death link, so a SIGKILL / OOM / crash of the clio server orphans them
    to init -- the recurring ``uvx`` MCP-server pile-up. On Linux we prepend
    ``setpriv --pdeathsig SIGKILL --`` so the kernel reaps the child the instant
    its parent (the spawning clio process) dies. This is defense-in-depth on top of
    the process-group group-kill used for *graceful* shutdown; both enforce the same
    invariant -- no orphaned MCP children. A no-op where ``setpriv`` is unavailable
    (non-Linux / minimal images), where the process-group teardown still applies.
    """
    arg_list = list(args)
    if sys.platform != "linux":
        return command, arg_list
    setpriv = shutil.which("setpriv")
    if not setpriv:
        return command, arg_list
    return setpriv, ["--pdeathsig", "SIGKILL", "--", command, *arg_list]


def transport_for(spec: MCPServerSpec, *, cwd: str | None = None, starting: bool = False) -> Any:
    """Turn a spec into the ``server`` arg FastMCP's ``Client`` accepts.

    For stdio servers, ``cwd`` (when given) is the working directory the
    subprocess is spawned in, so the tool writes into that directory by default.
    For http servers the ``cwd`` is irrelevant and ignored. ``starting`` says that the server
    starts now: a fleet builds the transports of servers nobody may ever call.
    """
    if spec.transport == "stdio":
        cwd = os.path.abspath(cwd) if cwd else cwd
        # Fail-loud preflight (iowarp/clio-agent MCP spawn diagnosability): catch the
        # two preconditions that otherwise make the subprocess die post-spawn with a
        # bare ``os error 2`` and surface them precisely instead. A missing ``cwd`` (the
        # workspace dir: chdir target and ``CLIO_KIT_ARTIFACTS``) is recreated first.
        from clio_agent.tools.mount_failures import recreate_root  # noqa: PLC0415

        if cwd is not None and not recreate_root(cwd, "missing_before_transport"):
            raise MCPSpawnError(
                f"MCP server {spec.name!r}: working directory {cwd!r} does not exist, so "
                f"the stdio subprocess cannot start (chdir/artifacts-root ENOENT). "
                f"source={spec.source or 'unknown'}"
            )
        # Prefer the packaged module so an ambient shim cannot replace it.
        bundled = dmr.bundled_module_launcher(spec.command, spec.args) if spec.command else None
        from clio_agent.runtime.managed_launchers import resolve_launcher  # noqa: PLC0415

        # CLIO's own copy of a launcher it ships, never another on PATH; a Command Line
        # Tools stub (macOS ``/usr/bin/python3``) is not a launcher.
        resolved = bundled[0] if bundled is not None else resolve_launcher(spec.command)
        resolved_args = list(spec.args)
        launcher_env: dict[str, str] = {}
        if bundled is not None:
            resolved, resolved_args, launcher_env = bundled
        if not resolved:
            raise LauncherNotFound(
                f"MCP server {spec.name!r}: launcher command {spec.command!r} not found on "
                f"PATH (cannot spawn the stdio subprocess). Ensure it is installed and on "
                f"PATH for the clio-agent process. source={spec.source or 'unknown'}",
                command=spec.command,
            )

        env = stdio_environment(spec.env, command=spec.command, args=spec.args)
        env.update(launcher_env)
        npm = None
        if spec.npm:
            from clio_agent.tools.plugin_npm import npm_of_server  # noqa: PLC0415

            npm = npm_of_server(spec.npm, resolved, starting=starting)
            if npm is not None:
                env.update(npm.environment(env))
        # A desktop connector's server outside the session CLIO found gets its variables.
        from clio_agent.connectors.desktop_session import with_desktop_session  # noqa: PLC0415

        with_desktop_session(spec.connector or "", env)
        if cwd:
            # Pin clio-kit's artifacts root to the workspace so staged resources
            # and generated artifacts land in the workspace even when the
            # launcher (e.g. ``uv run --directory <pkg>``) changes the process
            # cwd away from it. ``artifacts_root()`` honours ``CLIO_KIT_ARTIFACTS``
            # before falling back to cwd, so this is the destination regardless of
            # what the model passes or omits.
            env["CLIO_KIT_ARTIFACTS"] = cwd
        # Isolate any uvx/``uv run`` MCP launcher onto a dedicated uv cache, unless the
        # DECLARATION explicitly set ``UV_CACHE_DIR`` (declaration wins; the developer's
        # ambient ``UV_CACHE_DIR`` is deliberately overridden — the whole point is
        # isolation from it). Two failures on the shared cache broke live servers:
        # (1) four concurrent cold-cache ``uvx`` spawns race building the same ephemeral
        # env archive, truncating ``pyvenv.cfg`` ("Cannot find home in ...archive-v0/
        # .../pyvenv.cfg") -> the proxy drops on ``list_tools`` and every tool-declaring
        # expert fails to build; (2) a concurrent ``uv cache prune/clean`` deletes
        # ephemeral envs out from under a RUNNING server (astral-sh/uv#11694). A
        # dedicated, clio-owned cache dir keeps MCP spawns off the shared cache both
        # collide on. Created lazily here so a deployment that never spawns stdio MCP
        # servers pays nothing.
        if "UV_CACHE_DIR" not in spec.env:
            uv_cache = _mcp_uv_cache_dir()
            uv_cache.mkdir(parents=True, exist_ok=True)
            env["UV_CACHE_DIR"] = str(uv_cache)
        # Spawn diet (#934): a learned, validated plan spawns the server's own
        # venv interpreter directly (dropping the resident launcher chain);
        # otherwise the declared command spawns and — when eligible — a learn
        # scan is scheduled against that live chain. Both outcomes are typed
        # inside spawn_diet.
        from clio_agent.tools import spawn_diet, spawn_diet_transport  # noqa: PLC0415

        diet = spawn_diet.diet_transport_args(spec.name, resolved, tuple(resolved_args), env)
        direct = None
        needs_deferred_provision = bool(spec.npm) and npm is None
        if diet is None:
            from clio_agent.tools.prepared_launch import prepared_launch  # noqa: PLC0415

            direct = prepared_launch(spec, env)
        if diet is None and direct is None and bundled is None:
            from clio_agent.tools.uv_provisioned_launch import provisioned_launch  # noqa: PLC0415

            # A provisioned ``uv run --project`` server starts from its environment,
            # so no spawn re-checks or re-syncs the project. When not yet provisioned,
            # defer outside-fence provisioning to actual spawn (connect) so building a
            # fleet never blocks on servers the caller does not start.
            direct = provisioned_launch(spec, resolved, resolved_args, env)
            if direct is None:
                from clio_agent.tools import mcp_prepare  # noqa: PLC0415

                if isinstance(
                    mcp_prepare.provision_plan(spec, resolved), mcp_prepare.ProvisionPlan
                ):
                    needs_deferred_provision = True
        elif diet is None and direct is None and bundled is not None:
            from clio_agent.tools import mcp_prepare  # noqa: PLC0415

            # The desktop's own clio-kit: where its server starts from is known once prepared.
            needs_deferred_provision |= mcp_prepare.builds_outside_fence() and isinstance(
                mcp_prepare.bundled_provision_plan(bundled), mcp_prepare.ProvisionPlan
            )
        if diet is not None:
            diet_command, diet_args, env = diet
            final_command, final_args = diet_command, diet_args
        elif direct is not None:
            final_command, final_args, env = direct
        else:
            final_command, final_args = resolved, resolved_args
        from clio_agent.connectors import shared_sandbox  # noqa: PLC0415 - import cycle
        from clio_agent.plugins.shared_sign_ins import NotAnsweredError  # noqa: PLC0415
        from clio_agent.runtime.sandbox import (  # noqa: PLC0415 - import cycle
            ConfinedSpawn,
            SandboxCompositionError,
            current_state,
        )
        from clio_agent.runtime.windows_containers import Containers, usable  # noqa: PLC0415
        from clio_agent.runtime.windows_read_access import REASON_SIGN_IN_SHARED  # noqa: PLC0415
        from clio_agent.runtime.workspace_limits import WorkspaceNotAnsweredError  # noqa: PLC0415
        from clio_agent.tools.mcp_confine import confine_stdio_server  # noqa: PLC0415

        state, shared = current_state(), None
        waits = ""
        if needs_deferred_provision and not starting and state and usable(state.details):
            # Its launcher runs in no container. Composing that launch would share the sign-in
            # of a server that then starts in one, from what is prepared.
            waits = "its environment is prepared when it starts"
        else:
            try:
                confined, env = confine_stdio_server(
                    spec.name,
                    final_command,
                    final_args,
                    env,
                    cwd,
                    connector=spec.connector or "",
                    served=shared_sandbox.served(spec),
                    source=spec.source or "",
                    handed=spec.handed,
                    kit=Path(spec.command).stem == "clio-kit",
                    packages=npm.folder if npm is not None else None,
                )
            except (NotAnsweredError, SandboxCompositionError) as exc:
                asked = isinstance(exc, NotAnsweredError) or isinstance(
                    exc.__cause__, WorkspaceNotAnsweredError
                )
                if starting or state is None or not asked:
                    raise
                waits = str(exc)  # by its start the person may have answered
            else:
                if confined.result.details.get(REASON_SIGN_IN_SHARED):
                    shared = confined.release
                    if not starting:  # it is open from composing the launch on
                        shared()
                        waits = "its sign-in is opened when it starts"
        if waits and state is not None:
            # This stands in until the launch is composed at its start, and is never what starts.
            say = ["-c", "import sys; sys.exit(sys.argv[1])", waits]
            confined, shared = ConfinedSpawn(sys.executable, say, {}, {}, state), None
            needs_deferred_provision = True
        # A dieted launch re-declares itself once its plan is dropped (VF-D9).
        transport = spawn_diet_transport.stdio_transport(
            spec,
            cwd,
            diet is not None,
            deferred_provision=needs_deferred_provision and not starting,
            contained=(final_command, *final_args)
            if confined.result.details.get("container") == Containers.usable
            else (),
            shared=shared,
        )(
            command=confined.command,
            args=confined.args,
            env=confined.launch_env(env),
            cwd=cwd,
            **confined.popen_kwargs,
        )
        from clio_agent.tools.fleet_serving import own_server_channel  # noqa: PLC0415

        own_server_channel(transport, confined)
        return dmr.attach_desktop_log(transport, spec.name, spec=spec)

    from fastmcp.client.transports import SSETransport, StreamableHttpTransport  # noqa: PLC0415

    from clio_agent.tools.mcp_http_client import mcp_http_client  # noqa: PLC0415
    from clio_agent.tools.mcp_runtime import _oauth_provider_from_config  # noqa: PLC0415

    remote_transport = SSETransport if spec.legacy_sse else StreamableHttpTransport
    return remote_transport(
        url=spec.url,
        headers=dict(spec.headers),
        auth=_oauth_provider_from_config(spec.url, spec.auth),
        httpx_client_factory=mcp_http_client,
    )


# The single canonical accepted transport set for raw dict specs. Every
# REST-installed MCP server routes its construction through
# :func:`transport_from_spec`, so this set is the one source of truth — no more
# per-site ``{http}`` vs ``{http, streamable-http}`` vs ``{http, streamable-http,
# sse}`` divergence. ``http``/``streamable-http`` share the Streamable-HTTP wire
# protocol (``StreamableHttpTransport``); ``sse`` is a DISTINCT FastMCP wire
# protocol (``SSETransport``) and is constructed separately in
# :func:`transport_from_spec`. All three are accepted here.
_STREAMABLE_HTTP_TRANSPORTS = frozenset({"http", "streamable-http"})
_HTTP_TRANSPORTS = _STREAMABLE_HTTP_TRANSPORTS | frozenset({"sse"})
_CANONICAL_TRANSPORTS = frozenset({"stdio"}) | _HTTP_TRANSPORTS
_HTTP_SPEC_FIELDS = frozenset({"transport", "url", "headers", "auth"})


def _runtime_http_headers(value: Any) -> dict[str, str]:
    """Validate runtime HTTP headers without stringifying invalid credential data."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise MCPTransportError("MCP HTTP 'headers' must be a mapping of strings")
    if not all(isinstance(key, str) and isinstance(item, str) for key, item in value.items()):
        raise MCPTransportError("MCP HTTP 'headers' keys and values must be strings")
    return dict(value)


def _runtime_http_credentials(spec: Mapping[str, Any], url: str) -> tuple[dict[str, str], Any]:
    """Resolve every supported runtime HTTP credential field, rejecting the rest."""
    unexpected = sorted(str(key) for key in spec if key not in _HTTP_SPEC_FIELDS)
    if unexpected:
        raise MCPTransportError(f"unsupported MCP HTTP field(s): {', '.join(unexpected)}")
    headers = _runtime_http_headers(spec.get("headers"))
    auth_config = _oauth_config_from_value(spec.get("auth"))

    from clio_agent.tools.mcp_runtime import _oauth_provider_from_config  # noqa: PLC0415

    return headers, _oauth_provider_from_config(url, auth_config)


def transport_from_spec(spec: Mapping[str, Any]) -> Any:
    """Turn a raw MCP runtime dict into a validated FastMCP transport.

    This is the ONE construction site for the runtime third-party MCP surface —
    the REST-installed MCP server specs stored on
    ``app.state.external_mcp_servers[sid]["spec"]``. It complements
    :func:`transport_for` (which takes the typed :class:`MCPServerSpec` and does
    ``which()`` / cwd / ``CLIO_KIT_ARTIFACTS`` pinning) by covering the dict-spec
    path used by the gact routes and agent builders.

    Accepted ``transport`` values are the single canonical set
    ``{stdio, http, streamable-http, sse}``. ``http``/``streamable-http`` connect
    via ``StreamableHttpTransport(url, headers, auth)``; ``sse`` is a DISTINCT FastMCP wire
    protocol and connects via ``SSETransport(url)`` — the same class FastMCP's own
    ``infer_transport`` selects for an ``/sse`` URL, so a real SSE MCP server's
    tools are actually reachable. ``stdio`` spawns a subprocess whose command is
    composed by :func:`clio_agent.runtime.sandbox.wrap_confined` — the single
    argv-prefix owner (#975) — with ``pdeathsig`` folded in so a REST-installed
    stdio child dies with the clio server instead of orphaning on a hard kill
    (Linux only; a no-op passthrough on Windows/macOS, exactly as that helper guards).

    Args:
        spec: The stored dict spec. ``transport`` selects the branch; ``command``
            (+ optional ``args``/``env``) drives stdio; ``url`` plus optional
            validated ``headers``/``auth`` drives the HTTP family.

    Returns:
        A ``fastmcp`` ``ClientTransport`` (``StdioTransport``,
        ``StreamableHttpTransport``, or ``SSETransport``) ready to hand to
        ``fastmcp.Client``.

    Raises:
        MCPTransportError: The spec is unusable — a stdio spec with no
            ``command``, an http-family spec with no ``url``, or a ``transport``
            outside the canonical accepted set.
    """
    from fastmcp.client.transports import (  # noqa: PLC0415
        SSETransport,
        StreamableHttpTransport,
    )

    transport_kind = str(spec.get("transport") or "").strip().lower()
    if transport_kind == "stdio":
        command = str(spec.get("command") or "").strip()
        if not command:
            raise MCPTransportError("stdio MCP transport spec requires a 'command'")
        raw_args = spec.get("args") or []
        raw_env = spec.get("env") or None
        command, raw_args, base_env = dmr.prepare_desktop_stdio(command, raw_args, raw_env)
        # The shared confinement owner also composes parent-death cleanup (#975) and,
        # on the MXC fence, publishes the server's loopback listeners (mcp_confine).
        from clio_agent.tools.mcp_confine import confine_spec_server  # noqa: PLC0415

        name = str(spec.get("name") or "configured")
        confined = confine_spec_server(
            name, command, list(raw_args), base_env, given=sorted(raw_env or ())
        )
        launch_env = confined.launch_env(base_env)
        return dmr.build_confined_stdio_transport(confined, launch_env, name, spec=spec)
    if transport_kind in _HTTP_TRANSPORTS:
        url = str(spec.get("url") or "").strip()
        if not url:
            raise MCPTransportError(f"{transport_kind} MCP transport spec requires a 'url'")
        headers, auth = _runtime_http_credentials(spec, url)
        from clio_agent.tools.mcp_http_client import mcp_http_client  # noqa: PLC0415

        # SSE and Streamable-HTTP are distinct wire protocols in FastMCP; route
        # each to its own transport class (matching ``infer_transport``) so the
        # server's tools are actually reachable. Both receive the exact same
        # validated credential surface.
        if transport_kind == "sse":
            return SSETransport(
                url=url, headers=headers, auth=auth, httpx_client_factory=mcp_http_client
            )
        return StreamableHttpTransport(
            url=url, headers=headers, auth=auth, httpx_client_factory=mcp_http_client
        )
    raise MCPTransportError(
        f"unknown MCP transport {transport_kind!r} "
        f"(expected one of {sorted(_CANONICAL_TRANSPORTS)})"
    )
