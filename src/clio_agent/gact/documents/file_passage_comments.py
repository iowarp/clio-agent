"""Comments on passages of a workspace file, attached to the next message.

The person selects text in a file's viewer and adds it to their message. The ``comment_session``
part is of kind ``file-passage``: each mark is a ``text-quote`` anchor whose ``source`` names the
file (``path``, ``workspace_id``), its lines when the viewer numbers them (``lines``) and the
file's revision when the passage was marked (``file_revision``, the ``stat:`` revision of the
reference list). The agent reads which file, which revision and which words. A passage kept by
a release that did not record the revision says ``file_revision_unknown``, and so does the agent's
text: the file's revision now is not passed off as the one the person read.

A session that does not name one file is refused with a typed reason (``invalid_comment_session``
422 naming it): ``file_passage_file_missing``, ``file_passage_mixed_files`` or
``file_passage_text_missing``.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from clio_agent.gact.documents.anchor_text import context_chars
from clio_agent.gact.documents.anchors import ResolvedMark
from clio_agent.gact.documents.comment_attachments import (
    CommentAttachment,
    CommentAttachmentError,
    RenderedAttachment,
)
from clio_agent.gact.documents.review_render import entry_block

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = ["render_file_passage_comments"]


def _passage_file(attachment: CommentAttachment) -> tuple[str, str]:
    """The ``(workspace_id, path)`` of the one file a session's passages are in.

    Raises:
        CommentAttachmentError: a typed reason (see the module docstring).
    """
    files: set[tuple[str, str]] = set()
    for mark in attachment.marks:
        source = mark.anchor.source
        path = source.get("path")
        if not isinstance(path, str) or not path.strip():
            raise CommentAttachmentError(
                f"file_passage_file_missing: {mark.label} does not name its file"
            )
        if not mark.anchor.exact.strip():
            raise CommentAttachmentError(
                f"file_passage_text_missing: {mark.label} quotes no text of its file"
            )
        files.add((str(source.get("workspace_id") or ""), path))
    if len(files) > 1:
        raise CommentAttachmentError(
            "file_passage_mixed_files: one comment session covers one file"
        )
    return files.pop()


def _revision_now(app: "FastAPI", session_id: str, workspace_id: str, path: str) -> str:
    """The file's revision as it is, or nothing when it is not in its workspace."""
    from clio_agent.gact.context_reference_domain import ContextReferenceError  # noqa: PLC0415
    from clio_agent.gact.context_references import _contained_file, _stat_revision  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    workspace = workspace_id or (session.workspace_id if session is not None else "")
    try:
        _root, target = _contained_file(app, workspace, path)
        return _stat_revision(target)
    except (ContextReferenceError, OSError):
        return ""


def render_file_passage_comments(
    app: "FastAPI",
    session_id: str,
    attachment: CommentAttachment,
    folder: Path,
    images: bool,
) -> RenderedAttachment:
    """The passages a person quoted from one workspace file, with the revision they read.

    A mark that does not say how the file was (sent at once) takes the file's revision now,
    so the message keeps it.
    """
    workspace_id, path = _passage_file(attachment)
    now = _revision_now(app, session_id, workspace_id, path)
    for mark in attachment.marks:
        source = mark.anchor.source
        if now and not source.get("file_revision") and not source.get("file_revision_unknown"):
            source["file_revision"] = now
    unknown = any(mark.anchor.source.get("file_revision_unknown") for mark in attachment.marks)
    marked = sorted({str(m.anchor.source.get("file_revision") or "") for m in attachment.marks})
    shared = marked[0] if len(marked) == 1 else ""
    header = [
        f"Comment on the workspace file {path}" + (f", revision {shared}." if shared else ".")
    ]
    if not now:
        header.append("The file is not in its workspace now (file_passage_file_gone).")
    elif unknown:
        header.append(
            "The revision the person marked was not recorded (file_passage_revision_unknown). "
            f"The file is at revision {now} now, so its text may differ from the words quoted."
        )
    elif shared and shared != now:
        header.append(f"The file has changed since: it is at revision {now} now.")
    blocks = ["\n".join(header)]
    width = context_chars()
    for mark in attachment.marks:
        anchor = mark.anchor
        found = ResolvedMark(mode="text", under=anchor.exact)
        found.lines.append(("Selected", f'"{anchor.exact}"'))
        if anchor.prefix.strip():
            found.lines.append(("Before", f'"...{anchor.prefix[-width:]}"'))
        if anchor.suffix.strip():
            found.lines.append(("After", f'"{anchor.suffix[:width]}..."'))
        lines = str(anchor.source.get("lines") or "")
        found.lines.append(("Source", f"{lines} of {path}" if lines else path))
        revision = str(anchor.source.get("file_revision") or "")
        if revision and not shared:
            found.lines.append(("Revision", revision))
        blocks.append(
            entry_block(mark.label, found, mark.comment, image_number=None, overflow_dir=folder)
        )
    return RenderedAttachment("\n\n".join(blocks))
