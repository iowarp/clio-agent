"""A subagent result that cannot fit its parent's context is saved to a file (#1844).

A result is returned whole when it fits the parent's remaining context
(:func:`clio_agent.gact.child_report_fit.report_fits`; there is no fixed size). A
result that does not is written once, exactly, to the reading session's spill folder,
the one oversize shell output uses (:mod:`clio_agent.tools.servers.shell_spill_store`),
so deleting the session deletes it. The caller gets the file's path and size and a
head excerpt instead of the content: the parent's context is not flooded, the model
can read the file with its file tools, and the user gets an "Open full result" link
(:func:`saved_result_block`).

The file name is short (``r-<digest>``) and the write goes through
:func:`clio_agent.platform_paths.win_extended_path`: a deep home on a Windows host
without long-path support put the handle-named file past MAX_PATH, the write failed,
and the parent got only a 2,000-character excerpt. A result that still cannot be
written is returned whole, never cut, with the typed reason
:data:`TASK_RESULT_SAVE_FAILED_REASON` and the error beside it; the parent's next step
compacts its context first if the report pushes it past the threshold.

A string result is saved as text; any other result as indented JSON whose parse
equals the result, and each long multi-line text field in it (a child's report) is
also saved beside it as its own text file, so the report reads as written instead of
as one escaped JSON line. A digest names each result, but only byte-identical files
are reused. Edited files stay in place; the original gets a numbered name. New files are
staged together before the parent's retained history is checked for publication.
"""

from __future__ import annotations

import filecmp
import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, ExitStack, nullcontext
from pathlib import Path
from typing import Any

from clio_agent.platform_paths import win_extended_path
from clio_agent.runtime import trace
from clio_agent.tools.servers.shell_spill_store import spill_directory, spill_root
from clio_agent.tools.shell_spill_presentation import format_size

#: Typed reason on a result written to a file instead of returned whole.
TASK_RESULT_SAVED_REASON = "task_result_saved_to_file"
#: Typed reason when the file could not be written; the result is returned whole.
TASK_RESULT_SAVE_FAILED_REASON = "task_result_save_failed"
#: Characters of the result's head returned beside the file.
RESULT_EXCERPT_CHARS = 2000


def _workspace_root(app: Any, session_id: str) -> Path:
    """The reading session's workspace root, else the folder shell spills fall back to."""

    session = app.state.sessions.get(session_id) if session_id else None
    workspace_id = str(getattr(session, "workspace_id", "") or "")
    workspace = app.state.workspaces.get(workspace_id) if workspace_id else None
    root = str(getattr(workspace, "root_path", "") or "")
    return Path(root) if root else spill_root(Path.cwd())


def _text_fields(path: Path, value: Any, stage: Callable[[Path, bytes], Path]) -> dict[str, str]:
    """Write each long multi-line text field of a mapping result beside its JSON file."""
    if not isinstance(value, Mapping):
        return {}
    # Use the key's position in the canonical JSON, independent of selection order
    # and which fields meet the spill threshold. Keep read_with in caller order.
    # The dash keeps these distinct from legacy <stem>.<sanitized-key>.md links.
    positions = {key: i for i, key in enumerate(sorted(value))}
    texts: dict[str, str] = {}
    for key, field in value.items():
        if isinstance(field, str) and "\n" in field and len(field) > RESULT_EXCERPT_CHARS:
            target = path.with_name(f"{path.stem}-{positions[key]}.md")
            texts[str(key)] = str(stage(target, field.encode("utf-8")))
    return texts


def _matches(target: str, content: bytes) -> bool:
    """Compare without loading a second copy of a potentially large report."""
    expected = memoryview(content)
    chunk = 64 * 1024
    with open(target, "rb") as stream:
        for offset in range(0, len(content), chunk):
            if stream.read(chunk) != expected[offset : offset + chunk]:
                return False
        return not stream.read(1)


def _write_once(
    path: Path, data: bytes, value: Any, publication: AbstractContextManager[None] | None
) -> tuple[Path, dict[str, str]]:
    """Stage the entire result outside the session's exportable folder before disclosure."""
    pending: list[tuple[str, str]] = []
    with ExitStack() as cleanup:

        def stage(destination: Path, content: bytes) -> Path:
            candidate = destination
            version = 0
            while True:
                target = win_extended_path(candidate)
                try:
                    info = os.lstat(target)
                except FileNotFoundError:
                    break
                if not stat.S_ISREG(info.st_mode):
                    raise FileExistsError(f"Not a regular task result file: {candidate}")
                if info.st_size == len(content) and _matches(target, content):
                    return candidate
                version += 1
                candidate = destination.with_stem(f"{destination.stem}-v{version}")
            if not pending:
                os.makedirs(win_extended_path(path.parent), exist_ok=True)
            handle, temporary = tempfile.mkstemp(
                dir=win_extended_path(path.parent.parent), prefix=".partial-"
            )
            cleanup.callback(Path(temporary).unlink, missing_ok=True)
            with os.fdopen(handle, "wb") as stream:
                stream.write(content)
            pending.append((temporary, target))
            return candidate

        primary = stage(path, data)
        texts = _text_fields(path, value, stage)
        if pending:
            races: list[tuple[str, str]] = []
            with publication if publication is not None else nullcontext():
                for temporary, target in pending:
                    # Publish without replacing a file created during staging.
                    try:
                        if os.name == "nt":
                            os.rename(temporary, target)
                        else:
                            os.link(temporary, target)
                    except FileExistsError:
                        races.append((temporary, target))
            # Concurrent readers may have published the same result. Compare
            # their files only after releasing the history guards.
            for temporary, target in races:
                if not stat.S_ISREG(os.lstat(target).st_mode) or not filecmp.cmp(
                    temporary, target, shallow=False
                ):
                    raise FileExistsError(f"Task result changed during publication: {target}")
        return primary, texts


def _read_hint(path: str) -> str:
    return f'fs_read_file(path="{path}", offset=1)'


def _moved_row(app: Any, session_id: str, row: Any) -> Any:
    from clio_agent.gact.session_tool_output import task_result_location

    saved = row.get("result_file") if isinstance(row, dict) else None
    if not isinstance(saved, dict) or saved.get("reason") != TASK_RESULT_SAVED_REASON:
        return row
    original = Path(str(saved.get("path") or ""))
    current = task_result_location(app, original, session_id=session_id)
    if current is None or current == original:
        return row
    # Sidecars are versioned independently of the JSON. Keep the exact field
    # selected by the producer even if persistence reordered the mapping.
    moved = {**saved, "path": str(current), "read_with": _read_hint(str(current))}
    texts = saved.get("text_files")
    if isinstance(texts, dict) and original.suffix == ".json":
        digest = original.stem.split("-v", 1)[0]
        moved["text_files"] = dict(texts)
        for key, name in texts.items():
            path = Path(str(name))
            if path.parent == original.parent and re.fullmatch(
                rf"{digest}-[0-9]+(?:-v[1-9][0-9]*)?\.md", path.name
            ):
                target = str(current.with_name(path.name))
                moved["text_files"][key] = target
                if saved.get("read_with") == _read_hint(str(path)):
                    moved["read_with"] = _read_hint(target)
    return {**row, "result_file": moved}


def current_task_links(app: Any, session_id: str, value: dict[str, Any]) -> dict[str, Any]:
    """Project only saved task links, never paths inside a task's own payload."""
    sessions = getattr(app.state, "sessions", None)
    session = sessions.get(session_id) if sessions is not None else None
    if not getattr(session, "metadata", {}).get("last_workspace_move"):
        return value
    for key in ("outcomes", "results"):  # wait_tasks and its compatibility name
        rows = value.get(key)
        if isinstance(rows, list):
            moved = [_moved_row(app, session_id, row) for row in rows]
            if any(new is not old for new, old in zip(moved, rows, strict=True)):
                return {**value, key: moved}
    return _moved_row(app, session_id, value)


def save_task_result(
    app: Any,
    session_id: str,
    handle: str,
    value: Any,
    encoded: str,
    *,
    publication: AbstractContextManager[None] | None = None,
) -> dict[str, Any]:
    """Save ``value`` for ``session_id`` and return the fields that replace the result.

    Args:
        app: The GACT app (resolves the session's workspace).
        session_id: The session reading the result; it owns the file.
        handle: The task handle, traced with the file.
        value: The (selected) result.
        encoded: ``value`` as the compact JSON the size bound was measured on.
        publication: Revalidate the read after staging and guard only final publication.

    Returns:
        ``result`` (``None``), ``result_file`` (path, size, reason) and
        ``result_excerpt`` (the head of ``encoded``), with no ``next_cursor``. When the
        file cannot be written, ``result`` is ``value`` whole and ``result_file`` carries
        :data:`TASK_RESULT_SAVE_FAILED_REASON` with the error.
    """

    text, suffix = (
        (value, ".txt")
        if isinstance(value, str)
        else (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True), ".json")
    )
    data = text.encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()[:16]
    name = f"r-{digest}{suffix}"
    path = spill_directory(_workspace_root(app, session_id), session_id=session_id) / name
    saved: dict[str, Any] = {
        "path": str(path),
        "bytes": len(data),
        "chars": len(encoded),
        "media_type": "text/plain" if suffix == ".txt" else "application/json",
        "reason": TASK_RESULT_SAVED_REASON,
    }
    try:
        primary, texts = _write_once(path, data, value, publication)
        saved["path"] = str(primary)
        if texts:
            saved["text_files"] = texts
        # A report reads as written from its own text file; JSON is written line by line.
        first = next(iter(texts.values()), saved["path"])
        saved["read_with"] = _read_hint(first)
    except OSError as exc:
        saved = {**saved, "reason": TASK_RESULT_SAVE_FAILED_REASON, "error": str(exc)}
    trace.event(
        "TOOLS",
        "task result saved reason=%s session=%s handle=%s chars=%d path=%s error=%s",
        saved["reason"],
        session_id,
        handle,
        len(encoded),
        saved["path"],
        saved.get("error", ""),
    )
    if saved["reason"] == TASK_RESULT_SAVE_FAILED_REASON:
        return {"result": value, "result_file": saved, "next_cursor": None}
    return {
        "result": None,
        "result_file": saved,
        "result_excerpt": encoded[:RESULT_EXCERPT_CHARS],
        "next_cursor": None,
    }


def saved_result_block(row: Mapping[str, Any], index: int) -> dict[str, Any] | None:
    """The "Full result saved" link for a row whose result went to a file."""

    saved = row.get("result_file")
    if not isinstance(saved, Mapping):
        return None
    ok = saved.get("reason") == TASK_RESULT_SAVED_REASON and bool(saved.get("path"))
    size = format_size(int(saved.get("bytes") or 0))
    return {
        "id": f"task-{index}-saved-result",
        "type": "link",
        "target": "file",
        "uri": str(saved.get("path") or "") if ok else "",
        "label": (
            f"Full result saved ({size})"
            if ok
            else f"Full result returned whole; it could not be saved ({size}): "
            f"{saved.get('error') or 'unknown error'}"
        ),
        "action_label": "Open full result" if ok else "",
        "text": str(row.get("result_excerpt") or ""),
        "detail": "Beginning of the result" if ok else "",
    }


__all__ = [
    "RESULT_EXCERPT_CHARS",
    "TASK_RESULT_SAVED_REASON",
    "current_task_links",
    "TASK_RESULT_SAVE_FAILED_REASON",
    "save_task_result",
    "saved_result_block",
]
