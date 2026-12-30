"""Import Claude Code plugins into the internal plugin record.

One importer per external format; this is the one for the Claude Code plugin
layout (``.claude-plugin/plugin.json`` with some of ``.mcp.json``, ``skills/``,
``hooks/hooks.json``, ``agents/*.md`` and ``commands/*.md``). It gives no source
special treatment. The mapping:

* A plugin whose only content is ``dependencies`` becomes a pack, so its members
  stay individually removable. ``dependencies`` on a plugin with content of its
  own become hard requirements.
* ``.mcp.json`` entries become the plugin's MCP servers (started lazily).
* ``skills/`` stays portable as is.
* ``hooks/hooks.json`` events map onto CLIO hook events; an event with no CLIO
  equivalent is reported with a typed reason. Other clients' hook files
  (``codex.json``, ``opencode.js``) are ignored.
* ``agents/*.md`` become defined subagents. Claude Code tool names map to CLIO
  tools; an unmappable tool is a typed import error, and a mapping that cannot
  carry the original tool's full behavior is a typed ``tool_mapped_lossy``
  warning. A ``model:`` pin becomes a model preference, not a requirement.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

from clio.versions import PluginRef, VersionRangeError, valid_plugin_id
from clio_agent.plugins.command_text import expand_plugin_text
from clio_agent.plugins.commands import read_commands
from clio_agent.plugins.findings import FindingCode, line_of
from clio_agent.plugins.frontmatter import FrontmatterError, split_frontmatter
from clio_agent.plugins.loader import read_skills, referenced_files, tree_digests
from clio_agent.plugins.manifest import validate_server, within
from clio_agent.plugins.records import (
    Diagnostic,
    HookRecord,
    PluginRecord,
    Severity,
    SkillRecord,
    SubagentRecord,
)
from clio_agent.plugins.server_variables import secrets_of, undeclared, undeclared_message
from clio_agent.runtime.command_environment import check_name

#: Claude Code tool name -> (CLIO tool names, the plugin that provides them).
TOOL_MAP: dict[str, tuple[tuple[str, ...], str]] = {
    "Read": (("fs_read_file",), "workspace"),
    "Glob": (("fs_glob",), "workspace"),
    "Grep": (("fs_search_text",), "workspace"),
    "Edit": (("fs_edit_file",), "workspace"),
    "MultiEdit": (("fs_edit_file",), "workspace"),
    "Write": (("fs_write_file",), "workspace"),
    "Bash": (("shell_bash",), "shell"),
    "WebFetch": (("web_fetch",), "web"),
    "WebSearch": (("web_search",), "web"),
    "Task": (("spawn_agent_task",), "delegation"),
    "Agent": (("spawn_agent_task",), "delegation"),
}

#: Claude Code tools whose CLIO counterpart covers only part of their behavior. Each
#: use is reported as a ``tool_mapped_lossy`` warning naming what the import loses.
LOSSY_TOOL_MAP: dict[str, str] = {
    "Grep": "Grep's multiline mode and its -A/-B split context have no fs_search_text "
    "counterpart; its regex, glob and files/content/count modes map directly",
}

#: Claude Code hook event -> CLIO hook event. Others are reported as unmapped.
HOOK_EVENT_MAP: dict[str, str] = {
    "PreToolUse": "PreToolUse",
    "PostToolUse": "PostToolUse",
    "UserPromptSubmit": "UserPromptSubmit",
    "UserPromptExpansion": "UserPromptExpansion",
    "Stop": "Stop",
    "SubagentStop": "SubagentStop",
    "SessionStart": "SessionStart",
    "SessionEnd": "SessionEnd",
    "PreCompact": "PreCompact",
}

_PLUGIN_ROOT = "${CLAUDE_PLUGIN_ROOT}"
_MANIFEST = ".claude-plugin/plugin.json"
_HOOKS_FILE = "hooks/hooks.json"
_EXECUTABLE_GLOBS = (".mcp.json", _HOOKS_FILE)


def _claude_manifest(root: Path) -> dict[str, Any]:
    path = root / ".claude-plugin" / "plugin.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _line(exc: Exception) -> int:
    """The line JSON stops at; 0 for a file that cannot be read at all."""

    return int(getattr(exc, "lineno", 0))


def _mcp_problem(code: str, message: str, plugin: str, line: int) -> Diagnostic:
    fix = "Correct .mcp.json. The plugin has none of the servers that are wrong in it."
    return Diagnostic("error", code, message, plugin, ".mcp.json", line, fix)


def _servers(root: Path, plugin: str) -> tuple[dict[str, dict[str, Any]], list[Diagnostic]]:
    path = root / ".mcp.json"
    if not path.is_file():
        return {}, []
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {}, [_mcp_problem("mcp_config_invalid", f".mcp.json: {exc}", plugin, _line(exc))]
    raw = data.get("mcpServers", data) if isinstance(data, dict) else {}
    servers: dict[str, dict[str, Any]] = {}
    diagnostics: list[Diagnostic] = []
    for name, entry in (raw or {}).items():
        if not isinstance(entry, dict):
            message, line = f"server {name!r} is not an object", line_of(text, str(name))
            diagnostics.append(_mcp_problem("mcp_server_invalid", message, plugin, line))
            continue
        converted = _server(entry)
        error = validate_server(root, str(name), converted)
        code = "mcp_server_invalid"
        if not error and (unfilled := undeclared(converted, secrets_of(converted))):
            code = FindingCode.plugin_variable_undeclared.value
            error = undeclared_message(str(name), unfilled)[0]
        if error:
            line = line_of(text, str(name))
            diagnostics.append(_mcp_problem(code, error, plugin, line))
            continue
        servers[str(name)] = converted
    return servers, diagnostics


def _expand(value: str) -> str:
    return value.replace(_PLUGIN_ROOT, "${PLUGIN_ROOT}")


def _server(entry: dict[str, Any]) -> dict[str, Any]:
    kind = str(entry.get("type") or ("stdio" if entry.get("command") else "streamable-http"))
    if kind == "http":
        kind = "streamable-http"
    if kind == "stdio":
        out: dict[str, Any] = {"type": "stdio", "command": str(entry.get("command") or "")}
        if entry.get("args"):
            out["args"] = [_expand(str(arg)) for arg in entry["args"]]
        if entry.get("env"):
            out["env"] = {str(k): _expand(str(v)) for k, v in entry["env"].items()}
        if entry.get("cwd"):
            out["cwd"] = _expand(str(entry["cwd"]))
        return out
    out = {"type": kind, "url": str(entry.get("url") or "")}
    if entry.get("headers"):
        out["headers"] = {str(k): str(v) for k, v in entry["headers"].items()}
    return out


def map_matcher(matcher: str) -> tuple[str, list[str]]:
    """Translate a Claude Code tool matcher into a CLIO tool regex.

    Returns ``(pattern, unmapped)``. A matcher of ``*`` or empty matches every tool.
    """

    text = str(matcher or "").strip()
    if text in ("", "*", ".*"):
        return "", []
    names: list[str] = []
    unmapped: list[str] = []
    for token in (part.strip() for part in text.split("|")):
        if not token:
            continue
        mapped = TOOL_MAP.get(token)
        if mapped is None:
            unmapped.append(token)
            continue
        names.extend(name for name in mapped[0] if name not in names)
    return "|".join(re.escape(name) for name in names), unmapped


def lossy_diagnostic(
    tokens: list[str], where: str, plugin: str, file: str, line: int = 0
) -> list[Diagnostic]:
    """A ``tool_mapped_lossy`` warning when ``tokens`` name a partially mapped tool."""

    lossy = [token for token in dict.fromkeys(tokens) if token in LOSSY_TOOL_MAP]
    if not lossy:
        return []
    detail = "; ".join(LOSSY_TOOL_MAP[token] for token in lossy)
    message = f"{where} maps {', '.join(lossy)} to CLIO tools that differ: {detail}"
    fix = "Name CLIO's own tools in a plugin written for CLIO, where the difference matters."
    return [Diagnostic("warning", "tool_mapped_lossy", message, plugin, file, line, fix)]


def _hooks(root: Path, plugin: str) -> tuple[list[HookRecord], list[Diagnostic], list[Path]]:
    path = root / "hooks" / "hooks.json"
    if not path.is_file():
        return [], [], []
    diagnostics: list[Diagnostic] = []

    def found(severity: Severity, code: str, message: str, line: int, fix: str) -> None:
        diagnostics.append(Diagnostic(severity, code, message, plugin, _HOOKS_FILE, line, fix))

    scripts: list[Path] = []
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        found("error", "hooks_invalid", f"{_HOOKS_FILE}: {exc}", _line(exc), "Correct the file.")
        return [], diagnostics, []
    hooks: list[HookRecord] = []
    events = data.get("hooks", {}) if isinstance(data, dict) else {}
    for event, groups in (events or {}).items():
        line = line_of(text, str(event))
        clio_event = HOOK_EVENT_MAP.get(event)
        if clio_event is None:
            found(
                "warning",
                "hook_event_unmapped",
                f"hook event {event!r} has no CLIO equivalent and does not run",
                line,
                f"Use one of {', '.join(HOOK_EVENT_MAP)}, or a @hook of clio's.",
            )
            continue
        for group_index, group in enumerate(groups or []):
            if clio_event == "UserPromptExpansion":
                # Its matcher names commands (``plugin:command``), not tools: kept as written.
                pattern, unmapped = str(group.get("matcher") or "").strip(), list[str]()
            else:
                matcher = str(group.get("matcher") or "")
                pattern, unmapped = map_matcher(matcher)
                tokens = [token.strip() for token in matcher.split("|")]
                diagnostics.extend(
                    lossy_diagnostic(tokens, f"{event} matcher", plugin, _HOOKS_FILE, line)
                )
            if unmapped:
                found(
                    "warning",
                    "hook_matcher_unmapped",
                    f"{event} matcher names tools with no CLIO equivalent: {', '.join(unmapped)}",
                    line,
                    f"CLIO knows {', '.join(TOOL_MAP)}.",
                )
                if not pattern:
                    continue
            for hook_index, entry in enumerate(group.get("hooks") or []):
                if entry.get("type") != "command":
                    found(
                        "warning",
                        "hook_type_unsupported",
                        f"{event} hook type {entry.get('type')!r} is not supported",
                        line,
                        'CLIO runs a hook of the type "command" from this file.',
                    )
                    continue
                command = str(entry.get("command") or "")
                for variable in (_PLUGIN_ROOT, "${PLUGIN_ROOT}"):
                    command = command.replace(variable, str(root))
                try:
                    argv = shlex.split(command)
                except ValueError as exc:
                    message = f"{event} command: {exc}"
                    found("error", "hooks_invalid", message, line, "Correct its quotes.")
                    continue
                if not argv:
                    continue
                for token in argv:
                    candidate = Path(token)
                    if candidate.is_absolute() and within(root, candidate) and candidate.is_file():
                        scripts.append(candidate)
                try:
                    declared = tuple(check_name(name) for name in entry.get("env") or ())
                except ValueError as exc:
                    message = f"{event} env: {exc}"
                    fix = "List the names of variables, without their values."
                    found("error", "hooks_invalid", message, line, fix)
                    continue
                hooks.append(
                    HookRecord(
                        env=declared,
                        id=f"{plugin}.{event.lower()}-{group_index}-{hook_index}",
                        event=clio_event,
                        kind="command",
                        command=argv[0],
                        args=tuple(argv[1:]),
                        tools=pattern,
                        timeout_ms=int(float(entry.get("timeout") or 30) * 1000),
                        dialect="claude-code",
                    )
                )
    return hooks, diagnostics, scripts


def _preloaded_skills(
    meta: dict[str, Any], name: str, plugin: str, skills: dict[str, SkillRecord], file: str
) -> tuple[str, list[Diagnostic]]:
    """The ``skills:`` an agent preloads, as Claude Code injects them: each one's whole text."""

    listed = meta.get("skills")
    listed = listed if isinstance(listed, list) else [listed] if listed else []
    blocks: list[str] = []
    missing: list[str] = []
    for raw in (str(item).strip() for item in listed):
        skill = skills.get(raw.split(":", 1)[1] if raw.startswith(f"{plugin}:") else raw)
        if skill is None:
            missing.append(raw)
            continue
        try:
            _, body = split_frontmatter(Path(skill.path).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, FrontmatterError):
            missing.append(raw)
            continue
        directory = Path(skill.path).parent
        blocks.append(
            f"# Skill: {skill.id}\nSkill directory (use as SKILL_ROOT): {directory}\n{body.strip()}"
        )
    found = (
        [
            Diagnostic(
                "warning",
                "skill_unmapped",
                f"subagent {name!r} preloads skills this plugin does not have: {', '.join(missing)}",
                plugin,
                file,
                1,
                "Add those skills to the plugin, or take them out of skills.",
            )
        ]
        if missing
        else []
    )
    return "\n\n".join(blocks), found


def _subagents(
    root: Path, plugin: str, skills: dict[str, SkillRecord] | None = None
) -> tuple[list[SubagentRecord], list[Diagnostic]]:
    base = root / "agents"
    if not base.is_dir():
        return [], []
    out: list[SubagentRecord] = []
    diagnostics: list[Diagnostic] = []
    for path in sorted(base.glob("*.md")):
        file = f"agents/{path.name}"
        try:
            meta, body = split_frontmatter(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, FrontmatterError) as exc:
            fix = "Start the file with a block between two --- lines, as YAML."
            message = f"{path.name}: {exc}"
            diagnostics.append(
                Diagnostic("error", "subagent_invalid", message, plugin, file, 1, fix)
            )
            continue
        meta = meta or {}
        name = str(meta.get("name") or path.stem)
        raw_tools = meta.get("tools")
        tool_names: list[str] = []
        providers: list[str] = []
        unmapped: list[str] = []
        if raw_tools is not None:
            listed = raw_tools if isinstance(raw_tools, list) else str(raw_tools).split(",")
            for token in (str(t).strip() for t in listed):
                if not token:
                    continue
                mapped = TOOL_MAP.get(token)
                if mapped is None:
                    unmapped.append(token)
                    continue
                tool_names.extend(n for n in mapped[0] if n not in tool_names)
                if mapped[1] not in providers:
                    providers.append(mapped[1])
            tokens = [str(t).strip() for t in listed]
            diagnostics.extend(lossy_diagnostic(tokens, f"subagent {name!r}", plugin, file, 1))
        if unmapped:
            # The agent still imports, with the tools CLIO has; the rest are named here.
            diagnostics.append(
                Diagnostic(
                    "warning",
                    "tool_unmapped",
                    f"subagent {name!r} runs without {', '.join(unmapped)}: no CLIO equivalent",
                    plugin,
                    file,
                    1,
                    f"CLIO knows {', '.join(TOOL_MAP)}.",
                )
            )
        preloaded, skill_diags = _preloaded_skills(meta, name, plugin, skills or {}, file)
        diagnostics.extend(skill_diags)
        prefers = {"model": str(meta["model"])} if meta.get("model") else {}
        if meta.get("effort"):
            prefers["effort"] = str(meta["effort"])
        out.append(
            SubagentRecord(
                id=name,
                description=str(meta.get("description") or ""),
                prompt=expand_plugin_text(
                    "\n\n".join(part for part in (body.strip(), preloaded) if part), root
                ),
                plugins=(plugin, *providers),
                tools=tuple(tool_names) if raw_tools is not None else None,
                prefers=prefers,
            )
        )
    return out, diagnostics


#: Claude Code plugin parts with no CLIO counterpart: named, never dropped silently.
_UNMAPPED_FOLDERS = {"output-styles": "output styles"}
_UNMAPPED_MANIFEST_KEYS = {"outputStyles": "output styles", "lspServers": "language servers"}


def _unmapped_components(root: Path, manifest: dict[str, Any], plugin: str) -> list[Diagnostic]:
    found = [
        f"{folder}/ ({what})"
        for folder, what in _UNMAPPED_FOLDERS.items()
        if (root / folder).is_dir()
    ]
    found += [
        f"{key} ({what})" for key, what in _UNMAPPED_MANIFEST_KEYS.items() if manifest.get(key)
    ]
    return [
        Diagnostic(
            "warning",
            "component_unmapped",
            f"{item} has no CLIO equivalent and does not load",
            plugin,
            "" if "/" in item else _MANIFEST,
            0,
            "Nothing to do, unless the plugin needs it.",
        )
        for item in found
    ]


def import_claude_plugin(
    root: Path, *, entry: dict[str, Any] | None = None, marketplace: str = ""
) -> PluginRecord:
    """Import the Claude Code plugin at ``root`` (its marketplace ``entry`` supplies defaults)."""

    root = root.resolve()
    entry = dict(entry or {})
    manifest = _claude_manifest(root)
    plugin = str(manifest.get("name") or entry.get("name") or root.name)
    diagnostics: list[Diagnostic] = []
    if not valid_plugin_id(plugin):
        diagnostics.append(
            Diagnostic(
                "error",
                "plugin_name_invalid",
                f"plugin name {plugin!r} is not a valid id",
                plugin,
                _MANIFEST,
                0,
                "Use lowercase letters, digits and single hyphens, at most 64.",
            )
        )
    dependencies: list[str] = []
    for value in manifest.get("dependencies") or entry.get("dependencies") or []:
        name = value.get("name") if isinstance(value, dict) else value
        try:
            dependencies.append(str(PluginRef.parse(str(name))))
        except VersionRangeError as exc:
            fix = 'Name a plugin, with a range when it needs one, such as "pdf@^1".'
            diagnostics.append(
                Diagnostic("error", "dependency_invalid", str(exc), plugin, _MANIFEST, 0, fix)
            )
    # A marketplace entry (or the plugin's manifest) may name exactly which skill
    # folders this plugin brings; several plugins can then share one source folder.
    listed = entry.get("skills", manifest.get("skills"))
    if isinstance(listed, str):
        listed = [listed]
    only = [str(item) for item in listed] if isinstance(listed, list) else None
    skills, skill_diags = read_skills(root, plugin, only)
    servers, server_diags = _servers(root, plugin)
    hooks, hook_diags, scripts = _hooks(root, plugin)
    subagents, subagent_diags = _subagents(root, plugin, {skill.id: skill for skill in skills})
    commands, command_diags = read_commands(root / "commands", plugin)
    command_diags += _unmapped_components(root, manifest, plugin)
    diagnostics += skill_diags + server_diags + hook_diags + subagent_diags + command_diags
    executable = list(_EXECUTABLE_GLOBS) + [p.relative_to(root).as_posix() for p in scripts]
    referenced = referenced_files(root, servers)
    exec_digest, text_digest = tree_digests(root, executable, referenced=referenced)
    has_content = bool(skills or servers or hooks or subagents or commands)
    is_pack = bool(dependencies) and not has_content
    return PluginRecord(
        id=plugin,
        version=str(manifest.get("version") or entry.get("version") or "0.0.0"),
        description=str(manifest.get("description") or entry.get("description") or ""),
        kind="pack" if is_pack else "plugin",
        format="claude-code",
        root=str(root),
        marketplace=marketplace,
        requires=() if is_pack else tuple(dependencies),
        members=tuple(dependencies) if is_pack else (),
        skills=tuple(skills),
        mcp_servers=servers,
        hooks=tuple(hooks),
        subagents=tuple(subagents),
        commands=tuple(commands),
        diagnostics=tuple(diagnostics),
        executable_digest=exec_digest,
        text_digest=text_digest,
        keywords=tuple(str(k) for k in entry.get("keywords") or manifest.get("keywords") or ()),
        category=str(entry.get("category") or manifest.get("category") or ""),
    )
