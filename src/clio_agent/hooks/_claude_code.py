"""Hooks of an imported Claude Code plugin, on the wire they were written for.

Such a program reads Claude Code's envelope (``tool_name`` such as ``Write``,
``tool_input.file_path``) and answers in Claude Code's form
(``hookSpecificOutput.additionalContext``, ``decision: "block"``, ``permissionDecision``).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from clio.hooks.events import HookEvent, PromptExpansionEvent, ToolResultEvent
from clio_agent.hooks._actions import NotAnAction
from clio_agent.hooks._command import CommandTransport
from clio_agent.hooks._hook import Hook
from clio_agent.hooks._reasons import record_hook_reason

#: CLIO's tool, and the Claude Code tool a hook knows it as. ``fs_write_file`` and
#: ``fs_edit_file`` take Claude Code's Write and Edit arguments, so a guard on ``Write|Edit``
#: reads the input it was written for.
CLAUDE_TOOL_NAMES: dict[str, str] = {
    "fs_read_file": "Read",
    "fs_glob": "Glob",
    "fs_search_text": "Grep",
    "fs_write_file": "Write",
    "fs_edit_file": "Edit",
    "shell_bash": "Bash",
    "web_fetch": "WebFetch",
    "web_search": "WebSearch",
    "spawn_agent_task": "Task",
}

#: For each tool, CLIO's argument and the ``tool_input`` key of Claude Code. An argument that
#: is not here has the same name in both.
CLAUDE_TOOL_INPUT_KEYS: dict[str, dict[str, str]] = {
    "fs_read_file": {"path": "file_path"},
    "fs_write_file": {"path": "file_path"},
    "fs_edit_file": {"path": "file_path"},
    "fs_search_text": {"query": "pattern", "file_glob": "glob", "mode": "output_mode"},
}

_DECISIONS = {"allow": "allow", "approve": "allow", "deny": "deny", "block": "deny", "ask": "ask"}


def claude_envelope(event: HookEvent) -> dict[str, Any]:
    """What a Claude Code hook reads about ``event``."""

    body: dict[str, Any] = {
        "session_id": event.session_id,
        "transcript_path": "",
        "cwd": event.cwd,
        "permission_mode": "default",
        "hook_event_name": event.event,
    }
    if event.tool_name is not None:
        names = CLAUDE_TOOL_INPUT_KEYS.get(event.tool_name, {})
        body["tool_name"] = CLAUDE_TOOL_NAMES.get(event.tool_name, event.tool_name)
        body["tool_input"] = {names.get(k, k): value for k, value in event.arguments.items()}
    if isinstance(event, ToolResultEvent):
        body["tool_response"] = {"success": not event.is_error}
    if event.prompt is not None:
        body["prompt"] = event.prompt
    if isinstance(event, PromptExpansionEvent):
        body |= {
            "expansion_type": "slash_command",
            "command_name": event.command_name,
            "command_args": event.command_args,
            "command_source": "plugin",
        }
    return body


def clio_answer(given: Mapping[str, Any], *, hook_id: str, event: str) -> dict[str, Any]:
    """Claude Code's answer in CLIO's form.

    Raises:
        NotAnAction: It has a decision neither of them knows.
    """

    specific = given.get("hookSpecificOutput")
    specific = specific if isinstance(specific, Mapping) else {}
    verdict = str(specific.get("permissionDecision") or given.get("decision") or "allow")
    decision = _DECISIONS.get(verdict.lower())
    if decision is None:
        raise NotAnAction(f"it returned the unknown decision {verdict!r}")
    if given.get("continue") is False:
        record_hook_reason("claude_code_continue_unsupported", hook_id=hook_id, event=event)
    context = specific.get("additionalContext") or given.get("additionalContext") or ""
    return {
        "decision": decision,
        "reason": str(specific.get("permissionDecisionReason") or given.get("reason") or ""),
        "additionalContext": str(context),
    }


class ClaudeCodeTransport(CommandTransport):
    """The programs of an imported plugin."""

    def body(self, hook: Hook, event: HookEvent) -> dict[str, Any]:
        del hook
        return claude_envelope(event)

    def protocol_environment(self, hook: Hook, event: HookEvent) -> dict[str, str]:
        env: dict[str, str] = {}
        if hook.source:
            env["CLAUDE_PLUGIN_ROOT"] = hook.source
        if event.cwd:
            env["CLAUDE_PROJECT_DIR"] = event.cwd
        return env

    def working_folder(self, event: HookEvent) -> Path:
        """The project's folder, where Claude Code starts a hook."""

        project = Path(event.cwd) if event.cwd else None
        return project if project is not None and project.is_dir() else Path.cwd()

    def answer(self, given: Mapping[str, Any], hook: Hook, event: HookEvent) -> Any:
        return clio_answer(given, hook_id=hook.id, event=event.event)


__all__ = [
    "CLAUDE_TOOL_INPUT_KEYS",
    "CLAUDE_TOOL_NAMES",
    "ClaudeCodeTransport",
    "claude_envelope",
    "clio_answer",
]
