"""How ``look_at_view`` reads in the transcript (CM1; file views FV-D3).

The row is "Look at view" on the view's title; the app says "in the background" of one that is not on
the person's screen. Expansion shows the image the agent saw
(a link to the kept image), what the view last reported, and what the snapshot could not
paint. A look that did not happen (no such view, a view not on screen, a refused
snapshot) is a failed row that says why. Exact arguments stay in Technical details.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["present"]

_FAILED = {
    "mcp_app_view_none": "No such view",
    "plugin_view_next_message": "Its tab is there from the next message",
    "mcp_app_view_ambiguous": "Several views are open",
    "mcp_app_view_not_shown": "The view is not on screen",
    "mcp_app_view_closed": "The view closed",
    # Answered by the surface after 30 s: off screen, or a frame that never replied.
    "view_not_visible": "The view is not on screen",
    "snapshot_unanswered": "The view did not answer",
}


def _text(key: str, label: str, text: str, **extra: Any) -> dict[str, Any]:
    return {"id": key, "type": "text", "label": label, "text": text, **extra}


def _listed(item: Mapping[str, Any]) -> str:
    """One open view in a refusal's list: an app view by server, a file view by path."""
    if item.get("kind") == "page":
        return f"{item.get('title')} ({item.get('renderer')})"
    if item.get("kind") == "file":
        return f"{item.get('title')} ({item.get('renderer') or 'file'} view, {item.get('path')})"
    return f"{item.get('title')} ({item.get('server')}, {item.get('app_instance_id')})"


def present(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
    """The finished look: the image, the view's report, and the gaps."""
    from clio_agent.gact.mcp_app_look import coverage_lines, lacks_text  # noqa: PLC0415

    row = structured if isinstance(structured, Mapping) else result
    row = row if isinstance(row, Mapping) else {}
    view = found if isinstance(found := row.get("view"), Mapping) else {}
    title = str(view.get("title") or args.get("view") or "view")
    blocks: list[dict[str, Any]] = []
    if row.get("ok") is False or not row.get("sha256"):
        reason = str(row.get("reason") or "")
        blocks.append(
            _text("outcome", "Not looked at", str(row.get("text") or reason), severity="warning")
        )
        views = row.get("views")
        if isinstance(views, list) and views:
            names = [_listed(item) for item in views if isinstance(item, Mapping)]
            blocks.append(_text("views", "Open views", "\n".join(names)))
        return {
            "action": "Look at view",
            "subject": title,
            "blocks": blocks,
            "summary": _FAILED.get(reason, "The view could not be looked at"),
            "status": "failed",
        }
    if row.get("artifact_id"):
        blocks.append(
            {
                "id": "image",
                "type": "link",
                "target": "artifact",
                "uri": row["artifact_id"],
                "media_type": "image/png",
                "label": f"What {title} showed",
            }
        )
    if view.get("kind") == "page":
        blocks.append(_text("view", "View", str(view.get("renderer") or title)))
    elif view.get("kind") == "file":
        blocks.append(
            _text(
                "view",
                "View",
                f"{view.get('renderer') or 'File'} view of {view.get('path') or title}",
            )
        )
    elif view.get("server"):
        blocks.append(
            _text(
                "view",
                "View",
                f"{title}, {view.get('server')} view opened by {view.get('tool')}",
            )
        )
    context = row.get("context_lines")
    if isinstance(context, list) and context:
        # The view's own report, line for line (it is data: keep its line breaks).
        report = "\n".join(str(x) for x in context)
        label = "View state" if view.get("kind") in ("file", "page") else "Last reported"
        blocks.append({"id": "context", "type": "code", "label": label, "text": report})
    if wrong := [str(x) for key in ("errors", "failed_requests") for x in row.get(key) or ()]:
        text = "\n".join(wrong)
        blocks.append(
            {"id": "errors", "type": "code", "label": "Errors", "text": text, "severity": "error"}
        )
    coverage = told if isinstance(told := row.get("coverage"), Mapping) else {}
    listed = coverage_lines(coverage) if coverage else []
    gaps = [line for line in listed if line.startswith("Not in the image")]
    if gaps:
        blocks.append(_text("gaps", "Snapshot gaps", "\n".join(gaps), severity="warning"))
    if row.get("not_drawn_on_screen"):
        blocks.append(
            _text(
                "source",
                "Picture",
                "Your window could not draw this view for the agent, so CLIO drew it in its own "
                "browser. What you picked or typed in yours is not in it.",
                severity="warning",
            )
        )
    pixels = row.get("pixels")
    size = f"{pixels[0]}×{pixels[1]} image" if isinstance(pixels, list) and len(pixels) == 2 else ""
    seen = "shown to the model" if row.get("attached_to_model") else ""
    partial = lacks_text(coverage)
    return {
        "action": "Look at view",
        "subject": title,
        "blocks": blocks,
        "summary": ", ".join(
            item for item in (size, "its text is missing" if partial else "", seen) if item
        )
        or "Looked",
        **({"status": "degraded"} if partial else {}),
    }
