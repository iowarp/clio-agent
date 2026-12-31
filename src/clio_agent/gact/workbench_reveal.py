"""Open a browser tab, workspace file/folder, or artifact in the workbench for the person.

When the person asks to *see* a web page, document, file, or artifact while the agent
works, the agent calls :func:`show_in_workbench` (or passes ``show=True`` to
``browser_open``). The server validates that the target actually exists in this
conversation or workspace and publishes a ``workbench.reveal`` event on the session
stream. The app opens a tab, marked as opened by CLIO, and decides where: in front while the
person is not using the panel, and behind the tab they are using otherwise
(``use-open-for-person.ts`` of gact-tui states the rule). It is no way for the agent to look at
something: ``look_at_view`` and the browser tools see it with nothing changed on screen.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from clio_agent.gact.events import Event
from clio_agent.runtime import trace
from clio_agent.tools.result_errors import ToolFailure

__all__ = [
    "WORKBENCH_REVEAL",
    "build_show_in_workbench_tool",
    "publish_workbench_reveal",
    "show_in_workbench",
]

#: Session SSE event telling the UI to open/focus an item in the workbench.
WORKBENCH_REVEAL = "workbench.reveal"

_VALID_KINDS = frozenset({"browser", "file", "folder", "artifact"})


class _RevealError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _active_session() -> tuple[Any, str]:
    from clio_agent.gact import context  # noqa: PLC0415

    app = context.active_app()
    session_id = str(context.active_session_id() or "").strip()
    if app is None or not session_id:
        raise _RevealError(
            "workbench_no_session",
            "show_in_workbench can only be called inside an active conversation.",
        )
    return app, session_id


def publish_workbench_reveal(app: Any, session_id: str, payload: Mapping[str, Any]) -> bool:
    """Publish a ``workbench.reveal`` SSE event for ``session_id`` when a bus is attached."""
    bus = getattr(getattr(app, "state", None), "bus", None)
    if bus is None or not session_id:
        return False
    event_payload = dict(payload)
    bus.publish(Event(type=WORKBENCH_REVEAL, session_id=session_id, payload=event_payload))
    trace.event(
        "WORKBENCH",
        "reveal session=%s kind=%s target=%s",
        session_id,
        event_payload.get("kind"),
        event_payload.get("page_id")
        or event_payload.get("artifact_id")
        or event_payload.get("path")
        or "",
    )
    return True


def _resolve_browser_target(app: Any, session_id: str, page_id: str | None) -> dict[str, Any]:
    from clio_agent.gact.browser.service import service  # noqa: PLC0415
    from clio_agent.gact.browser.settings import BrowserError  # noqa: PLC0415

    svc = service()
    if page_id:
        try:
            record = svc.owned(session_id, page_id)
        except BrowserError as exc:
            raise _RevealError("workbench_target_not_found", str(exc)) from exc
    else:
        pages = svc.session_pages(session_id)
        if not pages:
            raise _RevealError(
                "workbench_target_not_found",
                "No open browser page exists in this conversation to show.",
            )
        record = pages[-1]
    label = str(record.label or record.title or record.url() or record.id)
    return {
        "kind": "browser",
        "page_id": record.id,
        "session_id": session_id,
        "label": label,
        "url": record.url(),
    }


def _resolve_artifact_target(app: Any, session_id: str, artifact_id: str) -> dict[str, Any]:
    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415

    session = getattr(app.state, "sessions", {}).get(session_id)
    workspace_id = str(getattr(session, "workspace_id", "") or "")
    registry = get_registry(app)
    located = registry.get_by_artifact_id(artifact_id) if registry is not None else None
    if located is None:
        raise _RevealError(
            "workbench_target_not_found",
            f"Artifact {artifact_id!r} was not found.",
        )
    record, version = located
    return {
        "kind": "artifact",
        "artifact_id": version.artifact_id,
        "label": str(getattr(record, "name", "") or version.artifact_id),
        **({"workspace_id": workspace_id} if workspace_id else {}),
    }


def _resolve_path_target(
    app: Any,
    session_id: str,
    raw_path: str,
    *,
    requested_kind: str | None,
    line: int | None,
    find: str | None,
) -> dict[str, Any]:
    from clio_agent.gact.artifacts.minting import _contained, _workspace_root  # noqa: PLC0415

    session = getattr(app.state, "sessions", {}).get(session_id)
    workspace_id = str(getattr(session, "workspace_id", "") or "")
    root = _workspace_root(app, workspace_id)
    if root is None:
        raise _RevealError(
            "workbench_no_workspace",
            "This conversation has no resolved workspace root to open files from.",
        )
    candidate = Path(raw_path)
    resolved = (candidate if candidate.is_absolute() else (root / candidate)).resolve()
    if not _contained(resolved, root):
        raise _RevealError(
            "workbench_outside_workspace",
            f"Path {raw_path!r} is outside the active workspace.",
        )
    if not resolved.exists():
        raise _RevealError(
            "workbench_target_not_found",
            f"Path {raw_path!r} does not exist in the active workspace.",
        )
    rel = resolved.relative_to(root).as_posix()
    is_dir = resolved.is_dir()
    if requested_kind == "folder" and not is_dir:
        raise _RevealError(
            "workbench_target_kind_mismatch",
            f"Path {raw_path!r} is a file, not a folder.",
        )
    if requested_kind == "file" and is_dir:
        raise _RevealError(
            "workbench_target_kind_mismatch",
            f"Path {raw_path!r} is a folder, not a file.",
        )
    if is_dir:
        return {
            "kind": "workspace-folder",
            "path": rel,
            "workspace_id": workspace_id,
            "label": resolved.name or rel or "workspace",
        }
    payload: dict[str, Any] = {
        "kind": "workspace-file",
        "path": rel,
        "workspace_id": workspace_id,
        "label": resolved.name,
    }
    if line is not None and int(line) > 0:
        payload["line"] = int(line)
    if find:
        payload["find"] = str(find)
    return payload


def show_in_workbench(
    path: str | None = None,
    artifact_id: str | None = None,
    page_id: str | None = None,
    kind: str | None = None,
    line: int | None = None,
    find: str | None = None,
) -> dict[str, Any]:
    """Open a browser tab, workspace file/folder, or artifact in the workbench, for the person.

    Use this when the person asks to see one, or for the result they asked for, once, at the
    end. Never to look at something yourself: look_at_view, view_image and the browser tools
    change nothing on their screen. While they use the panel the tab opens behind theirs, marked
    as opened by CLIO: do not say that it is in front of them.
    Pass ``page_id`` (or ``kind="browser"`` for the latest open browser tab), ``path``
    for a workspace file or folder (optionally with ``line`` or ``find``), or
    ``artifact_id`` for an existing artifact.
    """
    try:
        app, session_id = _active_session()
        clean_kind = str(kind or "").strip().lower() or None
        if clean_kind is not None and clean_kind not in _VALID_KINDS:
            raise _RevealError(
                "workbench_argument_invalid",
                f"kind must be one of {', '.join(sorted(_VALID_KINDS))}.",
            )
        if clean_kind == "browser" or page_id:
            payload = _resolve_browser_target(
                app, session_id, str(page_id).strip() if page_id else None
            )
        elif clean_kind == "artifact" or artifact_id:
            if not artifact_id:
                raise _RevealError(
                    "workbench_argument_invalid",
                    "Showing an artifact requires artifact_id.",
                )
            payload = _resolve_artifact_target(app, session_id, str(artifact_id).strip())
        elif path:
            payload = _resolve_path_target(
                app,
                session_id,
                str(path).strip(),
                requested_kind=clean_kind,
                line=line,
                find=find,
            )
        else:
            raise _RevealError(
                "workbench_argument_invalid",
                "Provide path, artifact_id, page_id, or kind='browser' to show in the workbench.",
            )
    except _RevealError as exc:
        return ToolFailure({"ok": False, "error": exc.code, "message": exc.message})

    published = publish_workbench_reveal(app, session_id, payload)
    target = str(payload.get("path") or payload.get("artifact_id") or payload.get("page_id") or "")
    return {
        "opened": published,
        "kind": payload["kind"],
        "target": target,
        "label": str(payload.get("label") or target),
        **({"url": payload["url"]} if payload.get("url") else {}),
    }


def _subject(args: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    label = str(row.get("label") or "")
    if label:
        return label
    for key in ("path", "artifact_id", "page_id", "kind"):
        val = str(args.get(key) or "").strip()
        if val:
            return val
    return "workbench"


def _starting_show_in_workbench(args: Mapping[str, Any]) -> dict[str, Any]:
    return {"action": "Opening", "subject": _subject(args, {})}


def _present_show_in_workbench(
    args: Mapping[str, Any], result: Any, structured: Any
) -> dict[str, Any]:
    """Opened <what> for you: the subject opens it again, in front."""

    row = (
        structured
        if isinstance(structured, Mapping)
        else (result if isinstance(result, Mapping) else {})
    )
    name, kind = _subject(args, row), str(row.get("kind") or "")
    target = str(row.get("url") or row.get("target") or "")
    if not row.get("opened"):
        why = str(row.get("message") or "No window shows this conversation.")
        return {
            "action": "Open",
            "subject": name,
            "status": "failed",
            "summary": "Not opened",
            "blocks": [{"id": "refusal", "type": "text", "text": why, "severity": "error"}],
        }
    linked = {"artifact": "artifact", "browser": "url", "workspace-file": "file"}.get(kind)
    block: dict[str, Any] = {"id": "opened", "type": "text", "text": name}
    if linked and target:
        block = {"id": "opened", "type": "link", "target": linked, "uri": target, "label": name}
    where = {
        "id": "where",
        "type": "text",
        "text": "In the workbench, in a tab marked as opened by CLIO. It never takes the place of "
        "a tab you are using.",
    }
    blocks = [block, where]
    return {"action": "Opened", "subject": "opened", "summary": "for you", "blocks": blocks}


def build_show_in_workbench_tool() -> Any:
    """Build the ``show_in_workbench`` native tool."""
    from clio_agent.gact.agents.tool_instrumentation import native_tool  # noqa: PLC0415

    return native_tool(
        show_in_workbench,
        name="show_in_workbench",
        desc=(show_in_workbench.__doc__ or "").strip(),
        args={
            "path": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": None,
                "description": "Workspace-relative (or workspace-contained) file or folder path.",
            },
            "artifact_id": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": None,
                "description": "Artifact ID to open in the workbench.",
            },
            "page_id": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": None,
                "description": "Shared browser page ID (e.g. p1) to bring on screen.",
            },
            "kind": {
                "anyOf": [
                    {"type": "string", "enum": ["browser", "file", "folder", "artifact"]},
                    {"type": "null"},
                ],
                "default": None,
                "description": "Optional target kind; inferred from path/artifact_id/page_id when omitted.",
            },
            "line": {
                "anyOf": [{"type": "integer"}, {"type": "null"}],
                "default": None,
                "description": "Optional 1-based line number to jump to in a workspace file.",
            },
            "find": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": None,
                "description": "Optional text to highlight in a workspace file.",
            },
        },
        presentation=_present_show_in_workbench,
        presentation_start=_starting_show_in_workbench,
        domain="surfaces",
        title="Show in workbench",
        read_only=True,
        outside=False,
    )
