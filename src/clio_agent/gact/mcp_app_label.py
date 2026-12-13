"""What a view is called: its connector and its subject (FP-D2).

A view used to be named by its tool's imperative title ("Open a ParaView view"),
so every tab, reopen notice and frame read like a command. A view is named by what
it shows instead: ``"<connector>: <subject>"``.

* **Connector**: the label the person's saved connection carries (a catalog
  connector saves its entry name), else the catalog entry whose id is the server's
  namespace, else the tool's title, else the namespace itself.
* **Subject**: from the opening call's arguments, in the order the tool declares
  them. The first argument whose value names a file or a URL wins, reduced to its
  last path segment; otherwise the first short, single-line string argument. Code,
  long text and non-strings are never a subject.

The rule is presentation only; it decides nothing about the call.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger(__name__)

#: Longer values are text or code, not a name.
SUBJECT_MAX = 80
#: A label is cut to this many characters (the client truncates visually as well).
LABEL_MAX = 120

_PATHLIKE = re.compile(r"[\\/]|\.[A-Za-z0-9]{1,8}$")


def _mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        dumped = dump(by_alias=True, exclude_none=True)
        if isinstance(dumped, Mapping):
            return dumped
    return {}


def tool_title(tool: Any) -> str:
    """The tool's human title (``title`` or ``annotations.title``), or ``""``."""

    tool_map = _mapping(tool)
    title = getattr(tool, "title", None) or tool_map.get("title")
    if not title:
        annotations = getattr(tool, "annotations", None) or tool_map.get("annotations")
        title = getattr(annotations, "title", None) or _mapping(annotations).get("title")
    return str(title).strip() if isinstance(title, str) else ""


def _declared_order(tool: Any) -> list[str]:
    # MCP 2's ``input_schema`` first: reading its deprecated ``inputSchema`` alias warns.
    if isinstance(tool, Mapping):
        schema = tool.get("inputSchema")
    elif hasattr(tool, "input_schema"):
        schema = tool.input_schema
    else:
        schema = getattr(tool, "inputSchema", None) or _mapping(tool).get("inputSchema")
    properties = _mapping(schema).get("properties")
    return [str(key) for key in properties] if isinstance(properties, Mapping) else []


def _short(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or len(text) > SUBJECT_MAX or "\n" in text:
        return ""
    return text


def _last_segment(text: str) -> str:
    """The path's last segment that names something: a pattern segment of wildcards
    only (``data/pulse_series/*``) names its folder (``pulse_series``)."""

    trimmed = text.split("?", 1)[0].split("#", 1)[0].rstrip("/\\")
    segments = [part for part in re.split(r"[\\/]", trimmed) if part]
    for part in reversed(segments):
        if part.strip("*?[]{}.") and part not in ("~",):
            return part
    return segments[-1] if segments else text


_HOST_PORT_RE = re.compile(r"^(?:\[[^\]]+\]|(?:[A-Za-z0-9-]+\.)*[A-Za-z0-9-]+):[0-9]{1,5}$")
_NESTED_SUBJECT_KEYS = ("scene", "title", "label", "name", "output", "path")


def _is_host_port(text: str) -> bool:
    """Return True for a bare ``host:port`` / IP:port network endpoint (not a view name)."""
    return bool(_HOST_PORT_RE.match(text))


def _nested_subject(value: Any) -> str:
    """Extract a human-readable subject from a nested descriptor mapping (e.g. ``view``)."""
    if not isinstance(value, Mapping):
        return ""
    for key in _NESTED_SUBJECT_KEYS:
        candidate = _short(value.get(key))
        if not candidate or _is_host_port(candidate):
            continue
        if _PATHLIKE.search(candidate):
            return _last_segment(candidate)
        return candidate
    return ""


def call_subject(tool: Any, arguments: Mapping[str, Any] | None) -> str:
    """What the opening call was about, from its arguments (``""`` when nothing fits)."""

    if not arguments:
        return ""
    declared = _declared_order(tool)
    order = declared + [key for key in arguments if key not in declared]
    values = [v for key in order if (v := _short(arguments.get(key))) and not _is_host_port(v)]
    for value in values:
        if _PATHLIKE.search(value):
            return _last_segment(value)
    if values:
        return values[0]
    for key in order:
        if nested := _nested_subject(arguments.get(key)):
            return nested
    return ""


def connector_name(namespace: str | None) -> str:
    """The person-facing name of the server ``namespace`` (``""`` when none is known)."""

    if not namespace:
        return ""
    from clio_agent.gact.mcp_user_configuration import (  # noqa: PLC0415
        McpUserConfigurationError,
        user_mcp_labels,
    )

    try:
        label = user_mcp_labels().get(namespace, "")
    except McpUserConfigurationError as exc:
        # The broken file is reported where it is read for connections; here it only
        # means the saved label is unknown, so the catalog name is used.
        logger.info("mcp_app_label_unreadable_labels namespace=%s error=%s", namespace, exc)
        label = ""
    if label.strip():
        return label.strip()
    from clio_agent.connectors.entries import load_catalog  # noqa: PLC0415

    entry = load_catalog().entries.get(namespace)
    return entry.name if entry is not None else ""


#: Leading words of an opening tool's name that say "show" rather than what is shown.
_OPENING_VERBS = frozenset({"view", "open", "show", "display"})


def tool_subject(namespace: str | None, tool_name: str) -> str:
    """What an opening tool shows, from its name: ``kicad_view_board`` → ``board``.

    Used only when the call's arguments name nothing, so that two views of one connector
    (a board and its BOM) are not both called by the connector's name alone.
    """

    name = tool_name.strip()
    if namespace and name.startswith(f"{namespace}_"):
        name = name[len(namespace) + 1 :]
    words = [word for word in name.split("_") if word]
    if words and words[0].lower() in _OPENING_VERBS:
        words = words[1:]
    return " ".join(words)


def view_label(
    namespace: str | None,
    tool: Any,
    arguments: Mapping[str, Any] | None,
    *,
    tool_name: str = "",
) -> str:
    """``"<connector>: <subject>"``, or as much of it as is known.

    The subject comes from the call's arguments; when they name nothing and the name is
    the connector's, it comes from the opening tool's name (``tool_name``).
    """

    connector = connector_name(namespace)
    name = connector or tool_title(tool) or (namespace or "")
    subject = call_subject(tool, arguments)
    if not subject and connector:
        bare = tool_name or str(getattr(tool, "name", "") or _mapping(tool).get("name") or "")
        subject = tool_subject(namespace, bare)
    label = f"{name}: {subject}" if name and subject else name or subject
    return label[:LABEL_MAX]
