"""What makes a tool, a skill or an MCP server valid, for the SDK and the server alike.

The Python SDK applies these where a person writes a definition, and the server where it
loads one, so both say the same about the same mistake. The names the server's modules have
for them are these objects. Like all that a plugin's file imports, this module needs the
standard library alone.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

from clio._skill_imports import SKILL_FILE
from clio.versions import valid_plugin_id

#: The extension namespace of CLIO's own keys in a package's ``plugin.json``.
NAMESPACE = "ai.iowarp.clio"
#: The marketplace name of what scripts define: their agents, and the plugins those bring.
SCRIPT_MARKETPLACE = "script"
#: Where the plugin of a script's own parts says what they are: the functions stay there.
SCRIPT_FILE = f"{NAMESPACE}/script.json"
PLUGIN_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
MCP_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"

#: What every model provider takes as a tool's name.
TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
#: Events of a session's own life. A script makes and ends the session itself, before
#: and after anything a hook of its could be called for.
OWN_EVENTS = frozenset({"session_start", "session_end"})

CALLERS_DIRECT = "direct"
CALLERS_CODE = "code"
CALLERS_BOTH = "both"
#: Who may call a tool.
CALLERS = (CALLERS_DIRECT, CALLERS_CODE, CALLERS_BOTH)
#: A tool's default permission.
PERMISSIONS = ("allow", "ask", "deny")

_SKILL_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9]))*$")
_STDIO_FIELDS = {"type", "command", "args", "env", "cwd"}
_REMOTE_FIELDS = {"type", "url", "headers"}
_RESERVED_ENV = {"PLUGIN_ROOT", "PLUGIN_DATA"}


# --------------------------------------------------------------------------- #
# a name and a path
# --------------------------------------------------------------------------- #


def words_of(name: str) -> str:
    """The words of a class name: ``HDF5Reader`` is ``HDF5 Reader``."""

    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return " ".join(spaced.replace("_", " ").split())


def id_from(name: str) -> str:
    """A class name as an id: ``BugTriage`` is ``bug-triage``; empty when it makes none."""

    derived = re.sub(r"[\s-]+", "-", words_of(name)).strip("-").lower()
    return derived if valid_plugin_id(derived) else ""


def path_problem(path: str) -> str:
    """Why ``path`` is not one inside a plugin's folder, or ``""``."""

    parts = PurePosixPath(path)
    if not path.strip() or not path.isprintable():
        return "is not a path"
    if path.startswith("~") or parts.is_absolute() or ".." in parts.parts:
        return "leaves the plugin's folder"
    if "\\" in path or ":" in path:
        return "is written for one system only"
    return ""


# --------------------------------------------------------------------------- #
# a tool
# --------------------------------------------------------------------------- #


def check_callers(value: Any, where: str) -> str | None:
    """``value`` if it is a known caller setting (or ``None``); else ``ValueError``."""

    if value is None or value in CALLERS:
        return value
    raise ValueError(f"{where}: callers must be one of {', '.join(CALLERS)}, not {value!r}")


def check_permission(value: Any, where: str) -> str | None:
    """``value`` if it is a known default permission (or ``None``); else ``ValueError``."""

    if value is None or value in PERMISSIONS:
        return value
    raise ValueError(f"{where}: permission must be one of {', '.join(PERMISSIONS)}, not {value!r}")


def check_timeout(value: Any, where: str) -> float | None:
    """``value`` if it is a time limit in seconds (or ``None``); else ``ValueError``."""

    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < 1e9:
        raise ValueError(f"{where} must be a number of seconds above 0, not {value!r}")
    return float(value)


# --------------------------------------------------------------------------- #
# a skill
# --------------------------------------------------------------------------- #


def skill_identity(meta: Mapping[str, Any] | None) -> tuple[str, str]:
    """The name and description in a ``SKILL.md``'s frontmatter; empty when absent."""

    meta = meta or {}
    return str(meta.get("name") or ""), str(meta.get("description") or "").strip()


def skill_problem(name: str, description: str, *, folder: str | None = None) -> str:
    """Why a skill cannot be used, or ``""``; with ``folder``, the name must match it."""

    if not name:
        return f"{SKILL_FILE} has no name"
    if folder is not None and name != folder:
        return f"name {name!r} does not match its directory {folder!r}"
    if len(name) > 64 or not _SKILL_NAME.match(name):
        return f"name {name!r} must be lowercase letters, digits and single hyphens"
    if not description:
        return f"{SKILL_FILE} has no description"
    return ""


# --------------------------------------------------------------------------- #
# an MCP server
# --------------------------------------------------------------------------- #


def within(root: Path, candidate: Path) -> bool:
    """Whether ``candidate`` resolves inside ``root`` (spec section 4.1)."""

    try:
        candidate.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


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


__all__ = [
    "CALLERS",
    "CALLERS_BOTH",
    "CALLERS_CODE",
    "CALLERS_DIRECT",
    "MCP_SCHEMA",
    "NAMESPACE",
    "OWN_EVENTS",
    "PERMISSIONS",
    "PLUGIN_SCHEMA",
    "SCRIPT_FILE",
    "SCRIPT_MARKETPLACE",
    "SKILL_FILE",
    "TOOL_NAME",
    "check_callers",
    "check_permission",
    "check_timeout",
    "id_from",
    "path_problem",
    "skill_identity",
    "skill_problem",
    "validate_server",
    "within",
    "words_of",
]
