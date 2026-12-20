"""Observer-only tool presentation contract and bounded transcript projection.

Full blocks live on persisted Parts. Transport previews and content cursors are
derived from those blocks; neither is used to construct a model observation.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal
from urllib.parse import quote, urlencode

from pydantic import BaseModel, ConfigDict, Field

PAGE_CHARS = 2048


def recorded_presentation(
    part: Mapping[str, Any], args: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """Use the same recorded legacy display for transcript projection and paging."""
    from clio_agent.gact.agents.recorded_inspection_presentation import (
        legacy_inspection_presentation,
    )
    from clio_agent.gact.agents.skill_presentation import legacy_skill_presentation
    from clio_agent.gact.browser.presentation import legacy_browser_presentation
    from clio_agent.gact.storage.ndp_recorded_presentation import legacy_ndp_presentation
    from clio_agent.tools.tool_presentation import legacy_standard_mcp_presentation

    return (
        legacy_ndp_presentation(part, args)
        or legacy_skill_presentation(part, args)
        or legacy_inspection_presentation(part, args)
        or legacy_browser_presentation(part, args)
        or legacy_standard_mcp_presentation(part)
        or part.get("presentation")
    )


class PresentationBlock(BaseModel):
    """A provider-declared semantic result, independent of the raw tool result."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    type: Literal[
        "text",
        "markdown",
        "code",
        "diff",
        "terminal",
        "link",
        "check",
        "media",
        "item",
        "workspace_file",
    ]
    media_type: str = ""
    text: str = ""
    label: str = ""
    #: A child report's name (its task label) and the model it ran on.
    title: str | None = None
    model: str | None = None
    language: str = ""
    # "code": the file line number of the block's first line (a ranged read or a
    # search hit's context); "link" to a file: the line the link opens at.
    start_line: int | None = None
    line: int | None = None
    # "workspace_file" only (U3): the workspace-relative identity of a file the
    # agent inspected via view_image/view_pdf, so the transcript can show what
    # the agent actually saw. Never carries bytes -- the client fetches and
    # previews the file itself through the workspace file APIs, keyed by
    # ``workspace_id`` + ``path``, and verifies it is still the same file via
    # ``sha256`` (the same hash the tool's own hydration re-check uses).
    workspace_id: str = ""
    path: str = ""
    sha256: str = ""
    pages: list[int] = Field(default_factory=list)
    # "media" only: the index of the tool result's own content block that holds
    # the bytes, so they are kept once rather than copied into the view.
    content_index: int | None = None
    target: (
        Literal[
            "artifact",
            "resource",
            "session",
            "url",
            "file",
            "work",
            "surface",
            "connected_data",
            "memory",
            "task",  # a background task, by its handle: opens its row among the tasks
        ]
        | None
    ) = None
    state: Literal["pending", "in_progress", "completed"] | None = None
    previous_state: Literal["pending", "in_progress", "completed"] | None = None
    change: Literal["added", "removed", "status_changed", "unchanged"] | None = None
    uri: str = ""
    command: str = ""
    exit_code: int | None = None
    timed_out: bool = False
    channel: Literal["stdout", "stderr"] | None = None
    status: str = ""
    detail: str = ""
    duration_ms: float | None = None
    items: list[str] = Field(default_factory=list)
    action_label: str = ""
    result_kind: Literal["snapshot", "completion", "message"] | None = None
    severity: Literal["info", "warning", "error"] | None = None


class ToolPresentation(BaseModel):
    """Ordered result blocks authored by a tool's declared presenter."""

    model_config = ConfigDict(extra="forbid")
    action: str | None = None
    subject: str | None = None
    status: str | None = None
    summary: str = ""
    blocks: list[PresentationBlock] = Field(default_factory=list)
    diagnostic: str | None = None


def project_presentation(
    value: dict[str, Any] | None,
    session_id: str,
    call_id: str,
    *,
    running: bool = False,
    tool_name: str = "",
    message_id: str = "",
    result_sha256: str = "",
) -> dict[str, Any] | None:
    """Bound each block's transport body while retaining its durable identity.

    A media block never carries its bytes: it names them by ``uri`` (the tool media
    route), which serves them from the result's own content block.
    """

    if value is None:
        return None
    projected = {**value, "blocks": []}
    if tool_name and not value.get("action"):
        from clio_agent.tools.tool_presentation import MCP_PRESENTATION_ADAPTERS

        adapter = MCP_PRESENTATION_ADAPTERS.get(tool_name)
        if adapter is not None and adapter.action:
            projected["action"] = adapter.action
            # Older declared blocks can adopt today's header placement without
            # changing their persisted text, rerunning a tool, or reading a file.
            if not value.get("subject") and adapter.subject:
                projected["subject"] = adapter.subject
    for source in value.get("blocks", []):
        block = dict(source)
        if block["type"] == "media":
            block.pop("text", None)
            block["uri"] = tool_media_path(
                session_id,
                call_id,
                block["id"],
                message_id=message_id,
                result_sha256=result_sha256,
            )
            projected["blocks"].append(block)
            continue
        body = block.get("text", "")
        if block["type"] == "terminal":
            block["stream_offset"] = len(body)
        if len(body) > PAGE_CHARS:
            block["text"] = body[:PAGE_CHARS]
            block["content_ref"] = {
                "session_id": session_id,
                "call_id": call_id,
                "block_id": block["id"],
                "cursor": PAGE_CHARS,
                "total_chars": len(body),
            }
            if running and block["type"] == "terminal":
                block["text"] = body[-PAGE_CHARS:]
        projected["blocks"].append(block)
    return projected


def tool_media_path(
    session_id: str,
    call_id: str,
    block_id: str,
    *,
    message_id: str = "",
    result_sha256: str = "",
) -> str:
    """The route that serves one media block's bytes."""

    path = "/v1/sessions/{}/tools/{}/media/{}".format(
        *(quote(value, safe="") for value in (session_id, call_id, block_id))
    )
    query = {
        key: value
        for key, value in (("message_id", message_id), ("result_sha256", result_sha256))
        if value
    }
    return f"{path}?{urlencode(query)}" if query else path


def media_content(
    presentation: Mapping[str, Any] | None, content: Any, block_id: str
) -> tuple[str, str] | None:
    """``(media type, base64)`` of one media block: from the result content block it
    names, or the base64 an older recorded block carried itself."""

    for block in (presentation or {}).get("blocks") or []:
        if block.get("id") != block_id or block.get("type") != "media":
            continue
        index = block.get("content_index")
        if isinstance(index, int) and isinstance(content, list) and 0 <= index < len(content):
            item = content[index]
            if isinstance(item, Mapping) and item.get("data"):
                media_type = block.get("media_type") or item.get("mimeType") or ""
                return str(media_type), str(item["data"])
        if block.get("text"):
            return str(block.get("media_type") or ""), str(block["text"])
    return None


def presentation_page(block: dict[str, Any], cursor: int) -> dict[str, Any]:
    """Read one contiguous character page; reject invalid offsets explicitly."""

    body = block.get("text", "")
    if cursor < 0 or cursor > len(body):
        raise ValueError("presentation cursor outside block content")
    end = min(len(body), cursor + PAGE_CHARS)
    return {
        "text": body[cursor:end],
        "cursor": cursor,
        "next_cursor": end if end < len(body) else None,
        "total_chars": len(body),
    }
