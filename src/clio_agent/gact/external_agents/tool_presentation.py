"""Map external-agent tool calls into CLIO's shared ToolPresentation contract."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.gact.external_agents.types import as_mapping

_KIND_VERBS: dict[str, str] = {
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
    for key in ("path", "file_path", "command", "query", "pattern", "url"):
        val = raw_in.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()[:120]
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
    elif isinstance(tool_call.get("rawOutput"), str):
        chunks.append(str(tool_call["rawOutput"]))
    return "\n".join(chunks).strip()


def present_external_tool_call(tool_call: Mapping[str, Any]) -> dict[str, Any]:
    """Build a compact human presentation row following ``docs/tool-result-presentation.md``."""
    kind = str(tool_call.get("kind") or "other").strip().lower()
    verb = _KIND_VERBS.get(kind, "Tool")
    title = str(tool_call.get("title") or "").strip()
    target = _first_location(tool_call)
    status = str(tool_call.get("status") or "pending").strip().lower()
    outcome = (
        "denied"
        if status == "denied"
        else (
            "failed"
            if status in ("failed", "error")
            else (
                "cancelled"
                if status == "cancelled"
                else ("running" if status in ("pending", "in_progress") else "completed")
            )
        )
    )
    summary = title or (f"{verb} {target}".strip() if target else verb)
    result_text = _extract_content_text(tool_call) or str(tool_call.get("error") or "").strip()
    return {
        "schema_version": 1,
        "action": verb,
        "target": target or title,
        "summary": summary,
        "kind": kind,
        "outcome": outcome,
        "result_text": result_text[:4000] if result_text else "",
        "technical": {
            "tool_call_id": str(tool_call.get("toolCallId") or ""),
            "raw_input": tool_call.get("rawInput"),
            "raw_output": tool_call.get("rawOutput"),
        },
    }
