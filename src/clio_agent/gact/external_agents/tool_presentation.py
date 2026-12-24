"""Map external-agent tool calls into CLIO's shared ToolPresentation contract."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.gact.external_agents.types import as_mapping
from clio_agent.gact.parts import Part
from clio_agent.gact.tool_result_presentation import PresentationBlock, ToolPresentation

TERMINAL_TOOL_STATUSES = frozenset(
    {"completed", "succeeded", "failed", "error", "cancelled", "denied", "interrupted"}
)

ACP_KIND_VERBS: dict[str, str] = {
    "read": "Read",
    "edit": "Edit",
    "delete": "Delete",
    "move": "Move",
    "search": "Search",
    "execute": "Run",
    "think": "Think",
    "fetch": "Fetch",
    "switch_mode": "Switch mode",
}


def _first_location(tool_call: Mapping[str, Any]) -> str:
    locs = tool_call.get("locations")
    if isinstance(locs, list):
        for item in locs:
            if isinstance(item, Mapping) and isinstance(item.get("path"), str) and item["path"]:
                return item["path"]
            if isinstance(item, str) and item:
                return item
    raw_in = as_mapping(tool_call.get("rawInput"))
    for key in ("path", "file_path", "filepath", "command", "query", "pattern", "url"):
        val = raw_in.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_content_text(tool_call: Mapping[str, Any]) -> str:
    chunks: list[str] = []
    content = tool_call.get("content")
    if isinstance(content, list):
        for block in content:
            row = as_mapping(block)
            inner = as_mapping(row.get("content"))
            if isinstance(inner.get("text"), str) and inner["text"]:
                chunks.append(inner["text"])
            elif isinstance(row.get("text"), str) and row["text"]:
                chunks.append(row["text"])
            elif row.get("type") == "diff":
                path = str(row.get("path") or "")
                chunks.append(f"Modified {path}" if path else "Updated file")
    if not chunks:
        raw = tool_call.get("rawOutput")
        if isinstance(raw, str):
            chunks.append(raw)
        elif isinstance(raw, Mapping):
            for key in ("output", "text", "stdout", "stderr"):
                value = raw.get(key)
                if isinstance(value, str) and value:
                    chunks.append(value)
    return "\n".join(chunks)


def tool_input(call: Mapping[str, Any]) -> dict[str, Any]:
    """Preserve the peer's actual arguments, including non-object ACP inputs."""
    raw = call.get("rawInput")
    if isinstance(raw, Mapping):
        return dict(raw)
    if raw is not None:
        return {"input": raw}
    return {"locations": call["locations"]} if call.get("locations") else {}


def present_external_tool_call(tool_call: Mapping[str, Any]) -> dict[str, Any]:
    """Build a compact human presentation row following ``docs/tool-result-presentation.md``."""
    kind = str(tool_call.get("kind") or "other").strip().lower()
    verb = ACP_KIND_VERBS.get(kind, "Tool")
    title = str(tool_call.get("title") or "").strip()
    target = _first_location(tool_call)
    status = str(tool_call.get("status") or "pending").strip().lower()
    result = _extract_content_text(tool_call)
    blocks: list[PresentationBlock] = []
    if target:
        blocks.append(PresentationBlock(id="subject", type="text", label=target[:120], text=target))
    command = tool_input(tool_call).get("command")
    if isinstance(command, str) and command:
        blocks.append(PresentationBlock(id="output", type="terminal", command=command, text=result))
    elif result:
        blocks.append(
            PresentationBlock(id="output", type="code" if kind == "read" else "text", text=result)
        )
    if error := tool_call.get("error"):
        blocks.append(PresentationBlock(id="error", type="text", severity="error", text=str(error)))
    return ToolPresentation(
        action=verb,
        subject="subject" if target else None,
        summary="" if target else title,
        status=status,
        blocks=blocks,
    ).model_dump(exclude_none=True, exclude_unset=True)


def tool_parts(call: Mapping[str, Any], agent_id: str) -> tuple[Part, Part | None]:
    """Build the same call and result records for the stream and persisted history."""
    call_id = str(call["toolCallId"])
    name = str(call.get("name") or call.get("title") or call.get("kind") or "tool")
    status = str(call.get("status") or "pending")
    meta = {k: call[k] for k in ("started_at", "completed_at", "declined_reason") if k in call}
    request = Part(
        type="tool_call",
        id=call_id,
        call_id=call_id,
        tool_name=name,
        tool_title=str(call.get("title") or ""),
        status=status,
        input=tool_input(call),
        agent_id=agent_id,
        metadata=meta,
        presentation=call.get("presentation"),
    )
    if status not in TERMINAL_TOOL_STATUSES:
        return request, None
    failed = status not in ("completed", "succeeded")
    if status in ("cancelled", "denied"):
        meta = {**meta, "execution_outcome": status}
    result = Part(
        type="tool_result",
        id=f"{call_id}:result",
        call_id=call_id,
        tool_name=name,
        is_error=failed,
        text=str(
            call.get("error") or _extract_content_text(call) or (status.title() if failed else "")
        ),
        structured_content=call.get("rawOutput"),
        agent_id=agent_id,
        metadata=meta,
        presentation=call.get("presentation"),
    )
    if "duration_ms" in call:
        result.duration_ms = call["duration_ms"]
    return request, result
