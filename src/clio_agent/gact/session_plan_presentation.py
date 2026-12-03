"""How a ``plan_update`` row reads: what changed in the plan, and its status in words."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PureWindowsPath
from typing import Any

__all__ = ["present"]

_STATUS = {
    "draft": "Draft, in plan mode",
    "approved": "Approved, being worked on",
    "active": "Being worked on",
    "done": "Done",
    "abandoned": "Abandoned",
}


def present(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
    """The plan file, the status, and the written plan or the replaced passage."""
    del result
    row = structured if isinstance(structured, Mapping) else {}
    path = str(row.get("plan_file") or "")
    status = str(row.get("status") or "")
    blocks: list[dict[str, Any]] = []
    if path:
        name = PureWindowsPath(path).name
        blocks.append(
            {"id": "plan-file", "type": "link", "target": "file", "uri": path, "label": name}
        )
    if status:
        blocks.append(
            {"id": "status", "type": "text", "label": "Status", "text": _STATUS.get(status, status)}
        )
    change = str(row.get("change") or "")
    if change == "whole" and args.get("content"):
        blocks.append({"id": "plan", "type": "markdown", "text": str(args["content"])})
        summary = "Plan written"
    elif change == "passage":
        blocks.append(
            {"id": "old", "type": "text", "label": "Replaced", "text": str(row.get("old") or "")}
        )
        blocks.append({"id": "new", "type": "markdown", "text": str(row.get("new") or "")})
        summary = "Plan passage replaced"
    elif change == "evidence":
        summary = "Checklist evidence recorded"
    elif change == "wait":
        summary = "Plan waits on running work" if row.get("waiting_on") else "Plan wait ended"
    else:
        summary = f"Plan {status}" if status else "Plan unchanged"
    waits = row.get("waiting_on")
    if isinstance(waits, list) and waits:
        named = "\n".join(
            f"- {w.get('label') or w.get('kind')} ({w.get('handle')})"
            for w in waits
            if isinstance(w, Mapping)
        )
        blocks.append(
            {"id": "waiting-on", "type": "markdown", "text": f"**Waiting on**\n\n{named}"}
        )
    if row.get("reason"):
        blocks.append({"id": "reason", "type": "text", "label": "Why", "text": str(row["reason"])})
    rows = row.get("checklist")
    if isinstance(rows, list) and rows and change in {"evidence", "status"}:
        blocks.append({"id": "checklist", "type": "markdown", "text": _checklist_text(rows)})
    return {"subject": "plan-file" if path else "status", "summary": summary, "blocks": blocks}


def _checklist_text(rows: list[Any]) -> str:
    """Each acceptance checklist item with the evidence given for it, or that none is."""
    lines = ["**Acceptance checklist**", ""]
    for entry in rows:
        if not isinstance(entry, Mapping):
            continue
        evidence = str(entry.get("evidence") or "")
        lines.append(f"{entry.get('item')}. {entry.get('text')}")
        lines.append(f"   - Evidence: {evidence}" if evidence else "   - No evidence yet")
    return "\n".join(lines)
