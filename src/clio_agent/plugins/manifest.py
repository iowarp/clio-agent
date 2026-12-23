"""Agent Plugins 1.0.0 manifest and MCP configuration validation.

Implements the normative rules of the Agent Plugins Specification v1.0.0
(sections 4, 5, 7.2 and 8) for ``plugin.json`` and ``mcp.json``, plus the
validation CLIO defines for its own ``ai.iowarp.clio`` extension namespace.
Schemas are never fetched while loading a plugin.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from clio.versions import PluginRef, VersionRangeError, valid_plugin_id
from clio_agent.plugins.records import Diagnostic
from clio_agent.plugins.server_limits import SERVER_LIMIT_FIELDS, limits_problem

PLUGIN_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
MCP_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
NAMESPACE = "ai.iowarp.clio"
MANIFEST_FIELDS = (
    "$schema",
    "name",
    "version",
    "description",
    "author",
    "homepage",
    "repository",
    "license",
    "keywords",
    "category",
    "extensions",
)
_STRING_FIELDS = ("version", "description", "homepage", "repository", "license")
_EXTENSION_FIELDS = (
    "kind",
    "category",
    "requires",
    "members",
    "model",
    "prefers",
    "workflow_state",
    "catalogs",
    "connections",
    "defer",
    "servers",
    "kernel_bindings",
    "follows",
    "tabs",
    "accounts",
    "elicitation",
    "title",
    "navigation",
    "setup",
    "platforms",
    "external_agent",
)
#: Supported host platform names for ``ai.iowarp.clio.platforms``.
SUPPORTED_PLATFORMS = ("linux", "darwin", "windows")
_EXTERNAL_AGENT_FIELDS = frozenset(
    {
        "id",
        "protocol",
        "title",
        "description",
        "command",
        "args",
        "env",
        "url",
        "headers",
        "profile",
        "model_proxy",
        "mcp_bridge",
        "workspace_mode",
        "surfaces",
        "client_capabilities",
        "launcher",
        "subagent",
    }
)
#: Providers a plugin may ask account grants from (HS4); CLIO's own sign-in covers each.
ACCOUNT_PROVIDERS = ("github", "google_drive", "globus", "ndp")
_TAB_FIELDS = {"id", "title", "titles", "icon", "server", "resource"}
#: The id of a plugin's ``navigation`` page when it names none.
NAVIGATION_ID = "page"
_TAB_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_HTTPS_ORIGIN = re.compile(r"^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?$")
#: ``elicitation.audience``: the plugin's servers ask the person, never an agent helper.
ELICITATION_AUDIENCE = "person"
#: What one ``servers.<name>`` entry may set.
_SERVER_FIELDS = (
    "defer",
    "description",
    "callers",
    "permission",
    "timeout_s",
    "tools",
    *SERVER_LIMIT_FIELDS,
)
#: What one ``servers.<name>.tools.<tool>`` entry may set.
_SERVER_TOOL_FIELDS = ("callers", "permission", "timeout_s")
_STDIO_FIELDS = {"type", "command", "args", "env", "cwd"}
_REMOTE_FIELDS = {"type", "url", "headers"}
_RESERVED_ENV = {"PLUGIN_ROOT", "PLUGIN_DATA"}


class ManifestError(ValueError):
    """``plugin.json`` violates a fatal rule; the plugin must not load."""


def within(root: Path, candidate: Path) -> bool:
    """Whether ``candidate`` resolves inside ``root`` (spec section 4.1)."""

    try:
        candidate.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def read_manifest(root: Path, plugin: str = "") -> tuple[dict[str, Any], list[Diagnostic]]:
    """Load and validate ``plugin.json``. Raises :class:`ManifestError` when fatal."""

    path = root / "plugin.json"
    if not path.is_file():
        raise ManifestError(f"{root}: missing plugin.json")
    if not within(root, path):
        raise ManifestError(f"{root}: plugin.json resolves outside the plugin root")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"{path}: not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise ManifestError(f"{path}: the manifest must be a JSON object")
    return validate_manifest(data, plugin=plugin or root.name)


def validate_manifest(
    data: Mapping[str, Any], *, plugin: str = ""
) -> tuple[dict[str, Any], list[Diagnostic]]:
    """Validate a manifest object, returning the cleaned manifest and warnings."""

    warnings: list[Diagnostic] = []
    cleaned: dict[str, Any] = {}
    for key in data:
        if key not in MANIFEST_FIELDS:
            warnings.append(
                Diagnostic(
                    "warning",
                    "manifest_unknown_field",
                    f"plugin.json field {key!r} is not part of Agent Plugins 1.0.0; ignored",
                    plugin,
                )
            )
    schema = data.get("$schema")
    if schema != PLUGIN_SCHEMA:
        raise ManifestError(
            f"{plugin}: unsupported or missing $schema {schema!r}; expected {PLUGIN_SCHEMA}"
        )
    cleaned["$schema"] = schema
    name = data.get("name")
    if not isinstance(name, str) or not valid_plugin_id(name):
        raise ManifestError(
            f"{plugin}: name {name!r} must be 1-64 characters of a-z, 0-9, '-' or '.', "
            "start and end alphanumeric, with no '--' or '..'"
        )
    cleaned["name"] = name
    if "category" in data:
        if isinstance(data["category"], str):
            cleaned["category"] = data["category"].strip()
        else:
            warnings.append(
                Diagnostic(
                    "warning",
                    "manifest_invalid_category",
                    "plugin.json category must be a string; ignored",
                    plugin,
                )
            )
    for key in _STRING_FIELDS:
        if key in data:
            if not isinstance(data[key], str):
                raise ManifestError(f"{name}: {key} must be a string")
            cleaned[key] = data[key]
    if "author" in data:
        author = data["author"]
        if not isinstance(author, dict) or any(
            k not in ("name", "email", "url") or not isinstance(v, str) for k, v in author.items()
        ):
            raise ManifestError(f"{name}: author may only hold string name, email and url")
        cleaned["author"] = dict(author)
    if "keywords" in data:
        keywords = data["keywords"]
        if not isinstance(keywords, list) or not all(isinstance(k, str) for k in keywords):
            raise ManifestError(f"{name}: keywords must be a list of strings")
        cleaned["keywords"] = list(keywords)
    extensions = data.get("extensions")
    if extensions is not None and not isinstance(extensions, dict):
        warnings.append(
            Diagnostic(
                "warning", "manifest_extensions_ignored", "extensions is not an object", name
            )
        )
        extensions = None
    if isinstance(extensions, dict):
        for namespace, value in extensions.items():
            if namespace == NAMESPACE and not isinstance(value, dict):
                raise ManifestError(f"{name}: extensions.{NAMESPACE} must be an object")
        cleaned["extensions"] = dict(extensions)
    return cleaned, warnings


def _check_disclosure(ext: Mapping[str, Any], plugin: str) -> None:
    """``defer`` is a boolean; ``servers`` maps MCP server names to ``defer``,
    ``description`` (what the server is for, shown beside its deferred tool names),
    ``callers``, ``permission`` and ``timeout_s`` (the server's tool defaults),
    ``tools`` (the same three for one MCP tool, by the server's own tool name) and the
    limits of :mod:`.server_limits`."""
    from clio_agent.tools.declared_timeouts import check_timeout  # noqa: PLC0415
    from clio_agent.tools.tool_settings import check_callers, check_permission  # noqa: PLC0415

    def settings(row: Mapping[str, Any], where: str) -> None:
        try:
            check_callers(row.get("callers"), where)
            check_permission(row.get("permission"), where)
            check_timeout(row.get("timeout_s"), f"{where}.timeout_s")
        except ValueError as exc:
            raise ManifestError(str(exc)) from exc

    if "defer" in ext and not isinstance(ext["defer"], bool):
        raise ManifestError(f"{plugin}: {NAMESPACE}.defer must be true or false")
    servers = ext.get("servers", {})
    if not isinstance(servers, dict):
        raise ManifestError(f"{plugin}: {NAMESPACE}.servers must map MCP server names to objects")
    for name, row in servers.items():
        where = f"{plugin}: {NAMESPACE}.servers.{name}"
        if not isinstance(row, dict) or set(row) - set(_SERVER_FIELDS):
            raise ManifestError(f"{where} may set only {', '.join(_SERVER_FIELDS)}")
        if "defer" in row and not isinstance(row["defer"], bool):
            raise ManifestError(f"{where}.defer must be a boolean")
        if "description" in row and not isinstance(row["description"], str):
            raise ManifestError(f"{where}.description must be text")
        settings(row, where)
        if problem := limits_problem(row):
            raise ManifestError(f"{where}.{problem}")
        tools = row.get("tools", {})
        if not isinstance(tools, dict):
            raise ManifestError(f"{where}.tools must map tool names to objects")
        for tool, entry in tools.items():
            if not isinstance(entry, dict) or set(entry) - set(_SERVER_TOOL_FIELDS):
                raise ManifestError(
                    f"{where}.tools.{tool} may set only {', '.join(_SERVER_TOOL_FIELDS)}"
                )
            settings(entry, f"{where}.tools.{tool}")


def _check_host_semantics(ext: Mapping[str, Any], plugin: str) -> None:
    """Shape of ``title``, ``tabs``, ``navigation``, ``accounts`` and ``elicitation``.

    ``navigation`` is one page in the host's primary navigation: a tab's fields, with
    ``id`` defaulting to :data:`NAVIGATION_ID`, unique among the tabs. A tab's ``server``
    is checked against ``mcp.json`` by :func:`host_semantics`.
    """

    title = ext.get("title")
    if title is not None and (not isinstance(title, str) or not 1 <= len(title.strip()) <= 60):
        raise ManifestError(f"{plugin}: {NAMESPACE}.title must be text of 1 to 60 characters")
    tabs = ext.get("tabs", [])
    if not isinstance(tabs, list):
        raise ManifestError(f"{plugin}: {NAMESPACE}.tabs must be a list of objects")
    navigation = ext.get("navigation")
    if navigation is not None:
        if not isinstance(navigation, dict):
            raise ManifestError(f"{plugin}: {NAMESPACE}.navigation must be an object")
        # A page is a tab the host shows in its primary navigation: same fields, same ids.
        tabs = [*tabs, {"id": NAVIGATION_ID, **navigation}]
    seen: set[str] = set()
    for index, tab in enumerate(tabs):
        where = (
            f"{plugin}: {NAMESPACE}.navigation"
            if navigation is not None and index == len(tabs) - 1
            else f"{plugin}: {NAMESPACE}.tabs[{index}]"
        )
        if not isinstance(tab, dict) or set(tab) - _TAB_FIELDS:
            raise ManifestError(f"{where} may set only {', '.join(sorted(_TAB_FIELDS))}")
        tab_id = tab.get("id")
        if not isinstance(tab_id, str) or not _TAB_ID.match(tab_id) or tab_id in seen:
            raise ManifestError(f"{where}.id must be a unique id of a-z, 0-9 and '-'")
        seen.add(tab_id)
        title = tab.get("title")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 40:
            raise ManifestError(f"{where}.title must be text of 1 to 40 characters")
        _check_titles(tab.get("titles"), f"{where}.titles")
        if "icon" in tab and not isinstance(tab["icon"], str):
            raise ManifestError(f"{where}.icon must be an icon name")
        if "server" in tab and (not isinstance(tab["server"], str) or not tab["server"]):
            raise ManifestError(f"{where}.server must name a server in mcp.json")
        resource = tab.get("resource")
        if not isinstance(resource, str) or not resource.startswith("a2ui://"):
            raise ManifestError(f"{where}.resource must be an a2ui:// URI")
    accounts = ext.get("accounts", [])
    if not isinstance(accounts, list):
        raise ManifestError(f"{plugin}: {NAMESPACE}.accounts must be a list of objects")
    providers: set[str] = set()
    for index, account in enumerate(accounts):
        where = f"{plugin}: {NAMESPACE}.accounts[{index}]"
        if not isinstance(account, dict) or set(account) - {"provider", "scopes"}:
            raise ManifestError(f"{where} may set only provider and scopes")
        provider = account.get("provider")
        if provider not in ACCOUNT_PROVIDERS or provider in providers:
            raise ManifestError(
                f"{where}.provider must be one of {', '.join(ACCOUNT_PROVIDERS)}, once each"
            )
        providers.add(provider)
        scopes = account.get("scopes", [])
        if not isinstance(scopes, list) or not all(isinstance(s, str) and s for s in scopes):
            raise ManifestError(f"{where}.scopes must be a list of scope strings")
    elicitation = ext.get("elicitation", {})
    if not isinstance(elicitation, dict) or set(elicitation) - {"loopback", "origins", "audience"}:
        raise ManifestError(
            f"{plugin}: {NAMESPACE}.elicitation may set only loopback, origins and audience"
        )
    if "loopback" in elicitation and not isinstance(elicitation["loopback"], bool):
        raise ManifestError(f"{plugin}: {NAMESPACE}.elicitation.loopback must be true or false")
    if elicitation.get("audience", ELICITATION_AUDIENCE) != ELICITATION_AUDIENCE:
        raise ManifestError(
            f"{plugin}: {NAMESPACE}.elicitation.audience must be {ELICITATION_AUDIENCE!r}"
        )
    origins = elicitation.get("origins", [])
    if not isinstance(origins, list) or not all(
        isinstance(o, str) and _HTTPS_ORIGIN.match(o) for o in origins
    ):
        raise ManifestError(
            f"{plugin}: {NAMESPACE}.elicitation.origins must list https://host[:port] origins"
        )
    setup = ext.get("setup", {})
    files = setup.get("files", []) if isinstance(setup, dict) else None
    if (
        not isinstance(setup, dict)
        or set(setup) - {"files"}
        or not isinstance(files, list)
        or not all(_data_relative(path) for path in files)
    ):
        raise ManifestError(
            f"{plugin}: {NAMESPACE}.setup may set only files, a list of paths relative to "
            "the plugin's data folder"
        )


def _check_titles(titles: Any, where: str) -> None:
    """``titles``: optional, the ``title`` in other languages, ``{BCP 47 tag: text}``."""
    from clio_agent.tools.request_locale import normalize  # noqa: PLC0415

    if titles is None:
        return
    if not isinstance(titles, dict) or not all(
        isinstance(tag, str)
        and normalize(tag) == tag
        and isinstance(text, str)
        and 1 <= len(text.strip()) <= 40
        for tag, text in titles.items()
    ):
        raise ManifestError(
            f"{where} must map language tags (such as es or pt-BR) to text of 1 to 40 characters"
        )


def _data_relative(path: Any) -> bool:
    """A relative path that stays inside ``PLUGIN_DATA`` (no root, drive or ``..``)."""

    if not isinstance(path, str) or not path.strip() or "\\" in path:
        return False
    parts = path.split("/")
    return not path.startswith("/") and ":" not in parts[0] and ".." not in parts


def host_semantics(
    ext: Mapping[str, Any], plugin: str, servers: Mapping[str, Any]
) -> dict[str, Any]:
    """The plugin's normalized ``title``, ``tabs``, ``navigation``, ``accounts``,
    ``elicitation`` and ``setup``.

    ({} for none.) Each tab, and the navigation page, names its server: the declared
    one, or the plugin's only server. ``title`` is the plugin's readable name, for the
    host's UI. ``setup.files`` are the plugin's own state files under ``PLUGIN_DATA``
    that say the person has set it up (:mod:`clio_agent.plugins.setup_state`).
    """

    out: dict[str, Any] = {}
    if ext.get("title"):
        out["title"] = str(ext["title"]).strip()

    def normalized(tab: Mapping[str, Any]) -> dict[str, Any]:
        server = tab.get("server")
        if server is None:
            if len(servers) != 1:
                raise ManifestError(
                    f"{plugin}: tab {tab['id']!r} must name its server; mcp.json has "
                    f"{len(servers)} servers"
                )
            server = next(iter(servers))
        elif server not in servers:
            raise ManifestError(f"{plugin}: tab {tab['id']!r} names unknown server {server!r}")
        row = {
            "id": tab["id"],
            "title": tab["title"].strip(),
            "icon": str(tab.get("icon") or ""),
            "server": server,
            "resource": tab["resource"],
        }
        if tab.get("titles"):
            row["titles"] = {tag: text.strip() for tag, text in tab["titles"].items()}
        return row

    tabs = [normalized(tab) for tab in ext.get("tabs") or []]
    if tabs:
        out["tabs"] = tabs
    if ext.get("navigation"):
        out["navigation"] = normalized({"id": NAVIGATION_ID, **ext["navigation"]})
    accounts = [
        {"provider": row["provider"], "scopes": list(row.get("scopes") or [])}
        for row in ext.get("accounts") or []
    ]
    if accounts:
        out["accounts"] = accounts
    elicitation = ext.get("elicitation") or {}
    if elicitation.get("loopback") or elicitation.get("origins") or elicitation.get("audience"):
        out["elicitation"] = {
            "loopback": bool(elicitation.get("loopback")),
            "origins": [origin.lower() for origin in elicitation.get("origins") or []],
        }
        if elicitation.get("audience"):
            out["elicitation"]["audience"] = str(elicitation["audience"])
    setup_files = [str(path) for path in (ext.get("setup") or {}).get("files") or []]
    if setup_files:
        out["setup"] = {"files": setup_files}
    return out


def _check_platforms_and_external_agent(ext: Mapping[str, Any], plugin: str) -> None:
    """Validate optional ``platforms`` and ``external_agent`` declarations."""

    if "platforms" in ext:
        platforms = ext["platforms"]
        if not isinstance(platforms, list) or not all(
            isinstance(p, str) and p in SUPPORTED_PLATFORMS for p in platforms
        ):
            raise ManifestError(
                f"{plugin}: {NAMESPACE}.platforms must list only {', '.join(SUPPORTED_PLATFORMS)}"
            )
    raw = ext.get("external_agent")
    if raw is None:
        return
    where = f"{plugin}: {NAMESPACE}.external_agent"
    if not isinstance(raw, dict):
        raise ManifestError(f"{where} must be an object")
    extra = sorted(set(raw) - _EXTERNAL_AGENT_FIELDS)
    if extra:
        raise ManifestError(f"{where} has unknown field(s): {', '.join(extra)}")
    protocol = raw.get("protocol")
    if protocol not in ("acp", "a2a"):
        raise ManifestError(f"{where}.protocol must be 'acp' or 'a2a'")
    if "id" in raw and (not isinstance(raw["id"], str) or not valid_plugin_id(raw["id"])):
        raise ManifestError(f"{where}.id must be a valid plugin id")
    for text_key in ("title", "description", "profile", "workspace_mode"):
        if text_key in raw and not isinstance(raw[text_key], str):
            raise ManifestError(f"{where}.{text_key} must be a string")
    for bool_key in ("model_proxy", "mcp_bridge"):
        if bool_key in raw and not isinstance(raw[bool_key], bool):
            raise ManifestError(f"{where}.{bool_key} must be a boolean")
    if "surfaces" in raw and (
        not isinstance(raw["surfaces"], list)
        or not all(isinstance(s, str) and bool(s.strip()) for s in raw["surfaces"])
    ):
        raise ManifestError(f"{where}.surfaces must be a list of non-empty strings")
    if "client_capabilities" in raw and not isinstance(raw["client_capabilities"], dict):
        raise ManifestError(f"{where}.client_capabilities must be an object")
    if protocol == "acp":
        has_cmd = isinstance(raw.get("command"), str) and bool(raw["command"].strip())
        launcher = raw.get("launcher")
        has_launcher = (
            isinstance(launcher, dict)
            and isinstance(launcher.get("module"), str)
            and bool(launcher["module"].strip())
        )
        if not has_cmd and not has_launcher:
            raise ManifestError(f"{where}: ACP agents must declare 'command' or 'launcher.module'")
        if "args" in raw and (
            not isinstance(raw["args"], list) or not all(isinstance(a, str) for a in raw["args"])
        ):
            raise ManifestError(f"{where}.args must be a list of strings")
        if "env" in raw and (
            not isinstance(raw["env"], dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in raw["env"].items())
        ):
            raise ManifestError(f"{where}.env must map string keys to string values")
    elif protocol == "a2a":
        url = raw.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ManifestError(f"{where}.url must be an http:// or https:// URL")
        if "headers" in raw and (
            not isinstance(raw["headers"], dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in raw["headers"].items())
        ):
            raise ManifestError(f"{where}.headers must map string keys to string values")
    if "subagent" in raw:
        sub = raw["subagent"]
        if not isinstance(sub, dict) or not isinstance(sub.get("id"), str) or not sub["id"].strip():
            raise ManifestError(f"{where}.subagent must be an object with a non-empty 'id'")
        if "description" in sub and not isinstance(sub["description"], str):
            raise ManifestError(f"{where}.subagent.description must be a string")


def clio_extension(manifest: Mapping[str, Any], plugin: str) -> dict[str, Any]:
    """Validate and return the ``ai.iowarp.clio`` extension object."""

    ext = dict((manifest.get("extensions") or {}).get(NAMESPACE) or {})
    unknown = sorted(set(ext) - set(_EXTENSION_FIELDS))
    if unknown:
        raise ManifestError(f"{plugin}: unknown {NAMESPACE} field(s): {', '.join(unknown)}")
    from clio_agent.plugins.kernel_bindings import check_shape  # noqa: PLC0415

    check_shape(ext.get("kernel_bindings"), plugin)
    kind = ext.get("kind", "plugin")
    if kind not in ("plugin", "pack"):
        raise ManifestError(f"{plugin}: {NAMESPACE}.kind must be 'plugin' or 'pack'")
    if "category" in ext and not isinstance(ext["category"], str):
        raise ManifestError(f"{plugin}: {NAMESPACE}.category must be a string")
    for key in ("requires", "members"):
        values = ext.get(key, [])
        if not isinstance(values, list):
            raise ManifestError(f"{plugin}: {NAMESPACE}.{key} must be a list of plugin ids")
        for value in values:
            try:
                PluginRef.parse(str(value))
            except VersionRangeError as exc:
                raise ManifestError(f"{plugin}: {NAMESPACE}.{key}: {exc}") from exc
    catalogs = ext.get("catalogs", [])
    connections = ext.get("connections", {})
    from clio_agent.tools.mcp_config import _validate_server_name  # noqa: PLC0415

    if not isinstance(connections, dict) or any(
        not isinstance(key, str)
        or _validate_server_name(key) is not None
        or not isinstance(value, str)
        or _validate_server_name(value) is not None
        for key, value in connections.items()
    ):
        raise ManifestError(f"{plugin}: connections must map tool namespaces to saved MCP names")
    follows = ext.get("follows")
    if follows is not None and (
        not isinstance(follows, str)
        or _validate_server_name(follows) is not None
        or connections.get(follows) != follows
    ):
        raise ManifestError(
            f"{plugin}: follows names a connector id and binds it with connections: {{<id>: <id>}}"
        )
    if not isinstance(catalogs, list) or not all(isinstance(c, str) and c for c in catalogs):
        raise ManifestError(f"{plugin}: {NAMESPACE}.catalogs must list built-in A2UI catalog ids")
    for key in ("model", "prefers", "workflow_state"):
        if key in ext and not isinstance(ext[key], dict):
            raise ManifestError(f"{plugin}: {NAMESPACE}.{key} must be an object")
    _check_disclosure(ext, plugin)
    _check_host_semantics(ext, plugin)
    _check_platforms_and_external_agent(ext, plugin)
    if kind == "pack" and not ext.get("members"):
        raise ManifestError(f"{plugin}: a pack must list its members")
    return ext


def read_mcp_config(root: Path, plugin: str) -> tuple[dict[str, dict[str, Any]], list[Diagnostic]]:
    """Load ``mcp.json`` (spec section 7.2). Invalid entries are skipped and reported."""

    path = root / "mcp.json"
    if not path.exists():
        return {}, []
    diagnostics: list[Diagnostic] = []
    if not path.is_file() or not within(root, path):
        return {}, [Diagnostic("error", "mcp_config_invalid", "mcp.json is not a file", plugin)]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {}, [Diagnostic("error", "mcp_config_invalid", f"mcp.json: {exc}", plugin)]
    if (
        not isinstance(data, dict)
        or set(data) != {"$schema", "mcpServers"}
        or data.get("$schema") != MCP_SCHEMA
        or not isinstance(data.get("mcpServers"), dict)
    ):
        return {}, [
            Diagnostic(
                "error",
                "mcp_config_invalid",
                f"mcp.json must hold exactly $schema ({MCP_SCHEMA}) and an mcpServers object",
                plugin,
            )
        ]
    servers: dict[str, dict[str, Any]] = {}
    for name, entry in data["mcpServers"].items():
        error = validate_server(root, str(name), entry)
        if error:
            diagnostics.append(Diagnostic("error", "mcp_server_invalid", error, plugin))
            continue
        servers[str(name)] = dict(entry)
    return servers, diagnostics


def validate_server(root: Path, name: str, entry: Any) -> str:
    """Return why one ``mcpServers`` entry is invalid, or an empty string."""

    # The gateway's rule (``tools.mcp_config``): a name prefixes its tools, and ``_``
    # separates that prefix, so a name with ``_`` or capitals never mounts.
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        return f"server {name!r}: names use lowercase letters, digits and '-' (no '_')"
    if not isinstance(entry, dict):
        return f"server {name!r}: must be an object"
    kind = entry.get("type")
    if kind == "stdio":
        extra = set(entry) - _STDIO_FIELDS
        if extra:
            return f"server {name!r}: unknown stdio field(s) {sorted(extra)}"
        command = entry.get("command")
        if not isinstance(command, str) or not command or " " in command.strip():
            return f"server {name!r}: command must be one executable token"
        if "/" in command and not command.startswith("./"):
            return f"server {name!r}: command must be a bare name or a ./ plugin path"
        if command.startswith("./") and not within(root, root / command):
            return f"server {name!r}: command escapes the plugin root"
        args = entry.get("args", [])
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            return f"server {name!r}: args must be a list of strings"
        env = entry.get("env", {})
        if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
            return f"server {name!r}: env must map names to strings"
        if _RESERVED_ENV & set(env):
            return f"server {name!r}: env may not set PLUGIN_ROOT or PLUGIN_DATA"
        cwd = entry.get("cwd")
        if cwd is not None:
            if not isinstance(cwd, str):
                return f"server {name!r}: cwd must be a string"
            if not (
                cwd.startswith("./")
                or cwd in ("${PLUGIN_ROOT}", "${PLUGIN_DATA}")
                or cwd.startswith(("${PLUGIN_ROOT}/", "${PLUGIN_DATA}/"))
            ):
                return f"server {name!r}: cwd must be ./..., ${{PLUGIN_ROOT}} or ${{PLUGIN_DATA}}"
            if cwd.startswith("./") and not within(root, root / cwd):
                return f"server {name!r}: cwd escapes the plugin root"
        return ""
    if kind in ("streamable-http", "sse"):
        extra = set(entry) - _REMOTE_FIELDS
        if extra:
            return f"server {name!r}: unknown {kind} field(s) {sorted(extra)}"
        url = entry.get("url")
        parsed = urlparse(url) if isinstance(url, str) else None
        if parsed is None or parsed.scheme not in ("http", "https") or not parsed.hostname:
            return f"server {name!r}: url must be an absolute http(s) URL"
        if parsed.username or parsed.password or parsed.fragment:
            return f"server {name!r}: url may not carry user information or a fragment"
        loopback = parsed.hostname in ("localhost", "127.0.0.1", "::1") or (
            parsed.hostname.startswith("127.")
        )
        if parsed.scheme == "http" and not loopback:
            return f"server {name!r}: non-loopback endpoints must use https"
        headers = entry.get("headers", {})
        if not isinstance(headers, dict) or not all(isinstance(v, str) for v in headers.values()):
            return f"server {name!r}: headers must map names to strings"
        lowered = [key.lower() for key in headers]
        if len(lowered) != len(set(lowered)):
            return f"server {name!r}: a header name repeats with different casing"
        return ""
    return f"server {name!r}: unknown type {kind!r}"
