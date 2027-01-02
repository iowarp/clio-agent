"""Declared, observer-only MCP adapters; clients need no tool-name heuristics."""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any

from clio_agent.tools.file_diff import unified_file_diff
from clio_agent.tools.file_policy import validate_read_path
from clio_agent.tools.fs_edit import PreviousContent, capture_previous_content
from clio_agent.tools.result_errors import structured_tool_result_error
from clio_agent.tools.shell_spill_presentation import saved_output_blocks
from clio_agent.tools.structured_reading import structured_markdown
from clio_agent.tools.task_envelope import settled_tool_result

logger = logging.getLogger(__name__)
Adapter = Callable[[Mapping[str, Any], Any, Any], dict[str, Any]]
Capture = Callable[[Mapping[str, Any]], Any]


@dataclass(frozen=True)
class PresentationAdapter:
    """Result presenter and optional pre-call evidence capture."""

    present: Adapter
    capture: Capture | None = None
    start: Capture | None = None
    action: str = ""
    subject: str = ""


MCP_PRESENTATION_ADAPTERS: dict[str, PresentationAdapter] = {}

_CODE_LANGUAGE_BY_SUFFIX = {
    ".c": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".css": "css",
    ".go": "go",
    ".h": "c",
    ".hpp": "cpp",
    ".html": "html",
    ".java": "java",
    ".js": "javascript",
    ".json": "json",
    ".jsx": "jsx",
    ".mjs": "javascript",
    ".php": "php",
    ".ps1": "powershell",
    ".py": "python",
    ".rb": "ruby",
    ".rs": "rust",
    ".sh": "shellscript",
    ".sql": "sql",
    ".toml": "toml",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".vue": "vue",
    ".xml": "xml",
    ".yaml": "yaml",
    ".yml": "yaml",
}

_CODE_LANGUAGE_BY_NAME = {"dockerfile": "dockerfile", "makefile": "make"}


def register_presentation_adapter(name: str, adapter: PresentationAdapter) -> None:
    """Register result semantics without modifying the upstream MCP server."""

    MCP_PRESENTATION_ADAPTERS[name] = adapter


def capture_tool_presentation(name: str, args: dict[str, Any]) -> Any:
    """Capture evidence through the declared lifecycle hook."""

    adapter = MCP_PRESENTATION_ADAPTERS.get(name)
    try:
        return adapter.capture(copy.deepcopy(args)) if adapter and adapter.capture else None
    except Exception:
        logger.exception("Tool presentation capture failed: %s", name)
        return None


def starting_presentation(name: str, args: Mapping[str, Any]) -> dict[str, Any] | None:
    """Expose declared invocation content before the result arrives."""

    from clio_agent.gact.tool_result_presentation import ToolPresentation

    adapter = MCP_PRESENTATION_ADAPTERS.get(name)
    if adapter is None or adapter.start is None:
        return None
    try:
        content = adapter.start(copy.deepcopy(args))
        if content is None:
            return None
        value = {**content, "action": adapter.action or None}
        return ToolPresentation.model_validate(value).model_dump(exclude_none=True)
    except Exception:
        logger.exception("Starting tool presentation failed: %s", name)
        return None


def _structured(result: Any) -> Mapping[str, Any]:
    row = result.get("structuredContent", {}) if isinstance(result, Mapping) else {}
    return row if isinstance(row, Mapping) else {}


def _combine_message_detail(mapping: Mapping[str, Any]) -> str:
    """Return a readable error line without dropping ``detail`` behind a generic ``message``."""

    raw_message = mapping.get("message")
    raw_detail = mapping.get("detail")
    message = raw_message.strip() if isinstance(raw_message, str) else ""
    detail = raw_detail.strip() if isinstance(raw_detail, str) else ""
    if message and detail and detail not in message:
        return f"{message} ({detail})"
    return message or detail


def _semantic_error_message(value: Any, fallback: str) -> str:
    """Return readable text from a typed tool-error envelope."""

    if isinstance(value, Mapping):
        message = _combine_message_detail(value)
        if message:
            return message
        error = value.get("error")
        if isinstance(error, Mapping):
            nested = _combine_message_detail(error)
            if nested:
                return nested
        if error:
            return str(error)
    return fallback


def standard_mcp_presentation(result: Any) -> dict[str, Any]:
    """Present standard MCP content or readable recorded structured values."""

    blocks: list[dict[str, Any]] = []
    semantic_error = structured_tool_result_error(result)
    failed = semantic_error is not None
    content = result.get("content", []) if isinstance(result, Mapping) else []
    for index, item in enumerate(content):
        if not isinstance(item, Mapping):
            continue
        block_id = f"content-{index}"
        if item.get("type") == "text" and isinstance(item.get("text"), str):
            text = item["text"]
            decoded: Any = text
            try:
                decoded = json.loads(text)
            except json.JSONDecodeError:
                pass
            if failed:
                blocks.append(
                    {
                        "id": block_id,
                        "type": "text",
                        "label": "Request failed",
                        "text": _semantic_error_message(decoded, text),
                        "severity": "error",
                    }
                )
                continue
            duplicate = False
            if "structuredContent" in result:
                try:
                    duplicate = decoded == result["structuredContent"]
                except json.JSONDecodeError:
                    pass
            if not duplicate:
                blocks.append({"id": block_id, "type": "text", "text": text})
        elif item.get("type") in {"image", "audio"}:
            label = str(item["type"]).capitalize() + (
                f" ({item['mimeType']})" if item.get("mimeType") else ""
            )
            # The bytes stay once, in the result's own content block; the view
            # names that block rather than copying its base64.
            if item.get("path"):
                blocks.append(
                    {
                        "id": block_id,
                        "type": "link",
                        "target": "file",
                        "path": str(item["path"]),
                        "media_type": str(item.get("mimeType") or ""),
                        "label": label,
                    }
                )
            else:
                blocks.append(
                    {
                        "id": block_id,
                        "type": "media",
                        "media_type": str(item.get("mimeType") or ""),
                        "label": label,
                        "content_index": index,
                    }
                    if item.get("data")
                    else {
                        "id": block_id,
                        "type": "text",
                        "media_type": str(item.get("mimeType") or ""),
                        "label": label,
                        "text": "Media payload unavailable in the retained tool result.",
                    }
                )
        elif item.get("type") in {"resource", "resource_link"}:
            resource = item.get("resource", item)
            if isinstance(resource, Mapping):
                if isinstance(resource.get("text"), str):
                    blocks.append({"id": block_id, "type": "text", "text": resource["text"]})
                elif resource.get("uri"):
                    blocks.append(
                        {
                            "id": block_id,
                            "type": "link",
                            "target": "url",
                            "uri": str(resource["uri"]),
                            "label": str(resource.get("name") or resource["uri"]),
                        }
                    )
    if not failed and not blocks and _structured(result):
        blocks.append(
            {
                "id": "structured-result",
                "type": "markdown",
                "text": structured_markdown(_without_boundary(_structured(result))),
            }
        )
    if failed and not blocks:
        message = result.get("message") if isinstance(result, Mapping) else None
        fallback = str(message or semantic_error or "The tool reported an error.")
        blocks.append(
            {
                "id": "semantic-error",
                "type": "text",
                "label": "Request failed",
                # A failed result's text twin is dropped; its structured value says why.
                "text": _semantic_error_message(
                    result, _semantic_error_message(_structured(result), fallback)
                ),
                "severity": "error",
            }
        )
    return {
        **({"status": "failed"} if failed else {}),
        "summary": "",
        "blocks": blocks,
    }


def _without_boundary(value: Mapping[str, Any]) -> Mapping[str, Any]:
    """The result less its sandbox diagnosis, which the client shows as its own notice
    (#1905): a ``boundary`` field shaped like one, not any field of that name."""
    boundary = value.get("boundary")
    if isinstance(boundary, Mapping) and {"kind", "confidence", "message"} <= set(boundary):
        return {key: item for key, item in value.items() if key != "boundary"}
    return value


def legacy_standard_mcp_presentation(part: Mapping[str, Any]) -> dict[str, Any] | None:
    """Repair an empty historical SDK presentation from its exact retained result."""
    current = part.get("presentation")
    if not isinstance(current, Mapping) or any(
        current.get(key)
        for key in ("action", "subject", "status", "summary", "blocks", "diagnostic")
    ):
        return None
    metadata = part.get("metadata")
    raw = metadata.get("result") if isinstance(metadata, Mapping) else None
    if (
        not isinstance(raw, Mapping)
        or not isinstance(raw.get("content"), list)
        or not _structured(raw)
        or raw.get("truncated")
    ):
        return None
    return standard_mcp_presentation(raw)


def present_mcp_result(
    name: str, args: Mapping[str, Any], result: Any, snapshot: Any = None
) -> dict[str, Any]:
    """Validate an adapter's output, falling back with a technical diagnostic."""

    from clio_agent.gact.tool_result_presentation import ToolPresentation

    try:
        args, result = copy.deepcopy(args), copy.deepcopy(result)
        adapter = MCP_PRESENTATION_ADAPTERS.get(name)
        value = (
            adapter.present(args, result, snapshot)
            if adapter
            else standard_mcp_presentation(result)
        )
        if adapter and adapter.action and (value.get("blocks") or value.get("summary")):
            value = {**value, "action": adapter.action}
        return ToolPresentation.model_validate(value).model_dump(exclude_none=True)
    except Exception:
        logger.exception("Tool presentation failed: %s", name)
        return {"summary": "", "blocks": [], "diagnostic": "presentation_failed"}


#: Observer-copy key carrying a write tool's pre-call :class:`PreviousContent`. The
#: GACT observer pops it before the copy reaches any wire, ledger or trace.
PREVIOUS_CONTENT_KEY = "_clio_previous_content"


def enrich_tool_observer_result(
    result: Any, args: dict[str, Any], snapshot: Any, *, name: str
) -> Any:
    """Attach presentation to the observer copy without changing the raw result."""

    if not isinstance(result, Mapping):
        return result
    enriched = {**result, "presentation": present_mcp_result(name, args, result, snapshot)}
    if isinstance(snapshot, PreviousContent):
        enriched[PREVIOUS_CONTENT_KEY] = snapshot
    return enriched


def observe_mcp_result(name: str, result: Any, args: dict[str, Any], snapshot: Any) -> Any:
    """Project the raw MCP result at the observation boundary only."""
    from clio_agent.tools.mcp_results import call_tool_result_to_observer

    return enrich_tool_observer_result(
        call_tool_result_to_observer(result), args, snapshot, name=name
    )


def _capture_write(args: Mapping[str, Any]) -> PreviousContent | None:
    """Keep the file as it was before the write, for the person's Undo."""
    return capture_previous_content(args.get("path"))


def _file_start(args: Mapping[str, Any]) -> dict[str, Any] | None:
    """Name the declared file before execution, without inventing its effects."""
    path = str(args.get("path") or "")
    if not path:
        return None
    return {
        "subject": "file-link",
        "summary": "",
        "blocks": [
            {
                "id": "file-link",
                "type": "link",
                "target": "file",
                "uri": path,
                "label": PureWindowsPath(path).name,
            }
        ],
    }


def _diff(args: Mapping[str, Any], result: Any, snapshot: Any) -> dict[str, Any]:
    row = _structured(result)
    diff = str(row.get("unified_diff") or "")
    if isinstance(snapshot, PreviousContent) and row.get("ok") is True:
        # A compact view: one context line around each change, from the pre-write copy.
        before = snapshot.content if snapshot.existed else ""
        if before is not None:
            # The captured before-copy preserves line endings. A text-mode read
            # here normalizes CRLF and makes unchanged Windows lines look edited.
            after = (
                Path(validate_read_path(snapshot.path, loads_whole_file=True))
                .read_bytes()
                .decode("utf-8", errors="replace")
            )
            diff = unified_file_diff(before, after, Path(snapshot.path).name, context=1)
    elif not diff and row.get("created") is True and isinstance(args.get("content"), str):
        # A new file's result no longer echoes its content as a diff (fs_edit); its
        # whole content is the call's own argument, so the view builds it from that.
        path = str(row.get("path") or args.get("path") or "")
        diff = unified_file_diff("", args["content"], PureWindowsPath(path).name)
    return {
        "subject": "file-link",
        "summary": "",
        "blocks": [
            {
                "id": "file-link",
                "type": "link",
                "target": "file",
                "uri": str(row.get("path") or args.get("path") or ""),
                "label": PureWindowsPath(str(row.get("path") or args.get("path") or "")).name,
            },
            # A refused write changed nothing: it has a reason, not an empty diff.
            *([{"id": "diff", "type": "diff", "text": diff}] if diff else []),
            *(
                {"id": note["reason"], "type": "text", "text": note["message"]}
                for note in row.get("notes") or []
            ),
        ],
    }


def _background_blocks(args: Mapping[str, Any], row: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What a command started in or handed to a background task says."""
    moved = row.get("status") == "moved_to_background"
    started = bool(args.get("background")) and bool(row.get("accepted"))
    if not moved and not started:
        return []
    handle = str(row.get("handle") or "")
    blocks: list[dict[str, Any]] = []
    if moved:
        blocks.append({"id": "moved", "type": "text", "text": str(row.get("moved") or "")})
    blocks.append(
        {
            "id": "task",
            "type": "text",
            "text": f"Runs in the background as task {handle}; its progress and a cancel "
            "control are in Work, under Background tasks.",
        }
    )
    if handle:
        blocks.append(
            {
                "id": "open-task",
                "type": "link",
                "target": "task",
                "uri": handle,
                "label": "Show the task in Work",
            }
        )
    return blocks


def _terminal(args: Mapping[str, Any], result: Any, snapshot: Any) -> dict[str, Any]:
    del snapshot
    # A native shell call settles as a task envelope; its output is the reply inside.
    row = _structured(settled_tool_result(result) or result)
    moved = row.get("status") == "moved_to_background"
    started_background = bool(args.get("background")) and bool(row.get("accepted"))
    exit_code = row.get("exit_code")
    timed_out = bool(row.get("timed_out"))
    limit = row.get("timeout_s")
    return {
        **(
            {"status": "failed"}
            if timed_out or isinstance(exit_code, int) and exit_code != 0
            else {}
        ),
        # The reply's own fact; a non-zero exit already shows as the terminal's exit code.
        "summary": "Moved to the background"
        if moved
        else "Started in the background"
        if started_background
        else (
            f"Timed out at its {limit:g} s limit"
            if isinstance(limit, int | float) and limit > 0
            else "Timed out"
        )
        if timed_out
        else "",
        "blocks": [
            *_background_blocks(args, row),
            {
                "id": "terminal",
                "type": "terminal",
                "command": str(row.get("command") or args.get("command") or ""),
                "detail": f"Working directory: {row.get('cwd') or args.get('cwd')}"
                if row.get("cwd") or args.get("cwd")
                else "",
                "text": str(row.get("stdout") or "") + str(row.get("stderr") or ""),
                "exit_code": exit_code,
                "timed_out": timed_out,
            },
            *saved_output_blocks(row),
        ],
    }


for _name, _action in (("fs_write_file", "Write"), ("fs_edit_file", "Edit")):
    register_presentation_adapter(
        _name,
        PresentationAdapter(
            _diff, _capture_write, start=_file_start, action=_action, subject="file-link"
        ),
    )
from clio_agent.tools.builtin_annotations import shell_tool_title

register_presentation_adapter(
    "shell_bash",
    PresentationAdapter(
        _terminal, start=lambda args: _terminal(args, {}, None), action=shell_tool_title()
    ),
)

# The file-inspection presenters (read, search, glob, list) live in their own module;
# importing it registers them.
from clio_agent.tools import fs_presentation as _fs_presentation  # noqa: E402,F401
from clio_agent.tools import git_presentation as _git_presentation  # noqa: E402,F401
from clio_agent.tools import search_presentation as _search_presentation  # noqa: E402,F401
