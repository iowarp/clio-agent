"""Agent Plugins 1.0.0 manifest and MCP configuration validation.

Implements the normative rules of the Agent Plugins Specification v1.0.0
(sections 4, 5, 7.2 and 8) for ``plugin.json`` and ``mcp.json``, plus the
validation CLIO defines for its own ``ai.iowarp.clio`` extension namespace. The keys that
declare parts of a plugin and what it may reach are read by :mod:`.manifest_parts`.

A key of that namespace this CLIO does not know refuses the plugin
(``manifest_key_unknown``): what CLIO does not know it cannot put on the plugin's card or
enforce. A marketplace that uses a new key states the first CLIO that knows it as its
``min_clio_version``, so an older one is asked to update instead.

Schemas are never fetched while loading a plugin.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from clio.versions import PluginRef, VersionRangeError, valid_plugin_id
from clio_agent.plugins.findings import FindingCode, ManifestError
from clio_agent.plugins.manifest_parts import (
    NEWER_CLIO,
    ManifestParts,
    check_id,
    check_object,
    check_page,
    check_title,
    check_titles,
    parse_parts,
)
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
    "viewers",
    "data",
    "network",
    "capabilities",
    "requirements",
    "runtimes",
    "roles",
    "settings",
)
SUPPORTED_PLATFORMS = ("linux", "darwin", "windows")
#: Providers a plugin may ask account grants from (HS4); CLIO's own sign-in covers each.
ACCOUNT_PROVIDERS = ("github", "google_drive", "globus", "ndp")
_TAB_FIELDS = ("id", "title", "titles", "icon", "server", "resource", "page")
#: The id of a plugin's ``navigation`` page when it names none.
NAVIGATION_ID = "page"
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
        check_object(tab, _TAB_FIELDS, where)
        check_id(tab.get("id"), where, seen)
        check_title(tab.get("title"), f"{where}.title")
        check_titles(tab.get("titles"), f"{where}.titles")
        if "icon" in tab and not isinstance(tab["icon"], str):
            raise ManifestError(f"{where}.icon must be an icon name")
        if ("page" in tab) == ("resource" in tab):
            raise ManifestError(
                f"{where} must name one of page and resource",
                fix="Give page, an HTML file of the plugin, or resource, an a2ui:// address "
                "of its MCP server",
            )
        if "page" in tab:
            check_page(tab["page"], f"{where}.page")
            if "server" in tab:
                raise ManifestError(
                    f"{where}.server goes with resource, and this one has a page",
                    fix="Remove server",
                )
            continue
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

    ({} for none.) A tab or page that shows a ``page`` of the plugin is not in here, because
    no server mounts it: :func:`manifest_parts` has it. Each tab, and the navigation page, names its server: the declared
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

    tabs = [normalized(tab) for tab in ext.get("tabs") or [] if "page" not in tab]
    if tabs:
        out["tabs"] = tabs
    if ext.get("navigation") and "page" not in ext["navigation"]:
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


def clio_extension(manifest: Mapping[str, Any], plugin: str) -> dict[str, Any]:
    """Validate and return the ``ai.iowarp.clio`` extension object."""

    ext = dict((manifest.get("extensions") or {}).get(NAMESPACE) or {})
    unknown = sorted(set(ext) - set(_EXTENSION_FIELDS))
    if unknown:
        raise _unknown_keys(unknown, plugin)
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
    platforms = ext.get("platforms", [])
    if not isinstance(platforms, list) or any(p not in SUPPORTED_PLATFORMS for p in platforms):
        raise ManifestError(
            f"{plugin}: {NAMESPACE}.platforms must list only {', '.join(SUPPORTED_PLATFORMS)}"
        )
    if kind == "pack" and not ext.get("members"):
        raise ManifestError(f"{plugin}: a pack must list its members")
    manifest_parts(ext, plugin)
    return ext


def manifest_parts(ext: Mapping[str, Any], plugin: str) -> ManifestParts:
    """The parts and access ``ext`` (:func:`clio_extension`) declares, as typed values.

    Raises:
        ManifestError: A value is not valid; its ``finding`` says which and what to write.
    """

    return parse_parts(ext, f"{plugin}: {NAMESPACE}", NAVIGATION_ID)


def _unknown_keys(unknown: list[str], plugin: str) -> ManifestError:
    """The refusal of keys this CLIO does not know, with the way out for both sides."""

    near = {
        key: match[0]
        for key in unknown
        if (match := difflib.get_close_matches(key, _EXTENSION_FIELDS, n=1))
    }
    meant = " ".join(f"Did you mean {name!r} in place of {key!r}?" for key, name in near.items())
    return ManifestError(
        f"{plugin}: unknown {NAMESPACE} field(s): {', '.join(unknown)}",
        code=FindingCode.manifest_key_unknown,
        fix=f"{meant} {NEWER_CLIO}".strip(),
    )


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
