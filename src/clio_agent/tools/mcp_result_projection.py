"""Bounded model-lane projection of complete MCP results.

This bounds the text that enters the MODEL's context, to the room one result has in
the calling model's context window (:mod:`clio_agent.tools.result_room`). It is
deliberately a DIFFERENT bound from ``limits.tool_result_chars``
(:func:`clio_agent.gact.evidence._bounded_tool_call_result`), which bounds the
preview stored in assistant metadata and shipped to the transcript UI: the two
lanes have different consumers and different failure modes (context budget vs
transcript payload size), so each owns its own bound and neither can silently
redirect the other. The raw evidence itself is never rewritten by either.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping
from pathlib import Path

from clio_agent.runtime import trace
from clio_agent.tools.result_outline import json_outline
from clio_agent.tools.result_room import CHARS_PER_TOKEN, ResultRoom, result_room

logger = logging.getLogger(__name__)

#: Typed reason logged when an oversize result could not be written to its file.
MODEL_TOOL_RESULT_SPILL_FAILED_REASON = "model_tool_result_spill_failed"
#: Typed reason traced when a saved JSON result could not be read back for its outline.
RESULT_OUTLINE_UNREADABLE_REASON = "result_outline_unreadable"
#: Typed reason traced when a result's structure did not fit the room and was left out.
RESULT_OUTLINE_OMITTED_REASON = "result_outline_omitted"
#: The injection source, and the fixed marker that opens a cut result's note.
RESULT_SPILLED_SOURCE = "result_spilled"
RESULT_SPILLED_MARKER = f"[clio: {RESULT_SPILLED_SOURCE}]"


def _say(piece: str, variables: Mapping[str, object]) -> str:
    """A piece of the note (a ``result_spilled*`` reminder; required, so never off)."""
    from clio_agent import injections  # noqa: PLC0415

    return injections.render(piece, variables) or ""


def transcript_tool_result_chars() -> int:
    """Character bound on the TRANSCRIPT/evidence preview of one tool result.

    Config: ``limits.tool_result_chars`` / ``CLIO_TOOL_RESULT_CHARS`` (default
    12000). Consumed by :func:`clio_agent.gact.evidence._bounded_tool_call_result`;
    resolved here, beside its model-lane sibling, so a tool that must size its own
    result's transcript copy (the shell tool, #887) reads the same single source
    instead of re-declaring the key.
    """

    from clio_agent import conf  # noqa: PLC0415

    return conf.resolve(
        "limits.tool_result_chars",
        env="CLIO_TOOL_RESULT_CHARS",
        default=12_000,
        cast=conf.as_int,
    )


def _snap_head(text: str, budget: int) -> tuple[str, bool]:
    """Slice up to ``budget`` leading chars, ending on a whole line when one is near."""
    head = text[: max(0, budget)]
    cut = head.rfind("\n")
    whole = cut > len(head) // 2
    if whole:
        head = head[:cut]
    return head, whole


def _snap_tail(text: str, budget: int) -> str:
    """Slice up to ``budget`` trailing chars, starting on a whole line when one is near."""
    if budget <= 0:
        return ""
    tail = text[-budget:]
    cut = tail.find("\n")
    if 0 <= cut < len(tail) // 2:
        tail = tail[cut + 1 :]
    return tail


def _head_tail_sample(text: str, budget: int) -> tuple[str, str, bool, str]:
    """Return ``(head, tail, head_whole_line, rendered_sample)`` fitting ``budget`` chars.

    When ``budget`` has room for both ends and the omitted-characters separator, shows
    head + separator + tail on line boundaries; otherwise falls back to a head-only slice.
    """
    if budget <= 0:
        return "", "", False, ""
    if len(text) <= budget:
        return text, "", True, text
    sep_reserve = 56
    if budget < sep_reserve + 80:
        head, whole = _snap_head(text, budget)
        return head, "", whole, head
    half = (budget - sep_reserve) // 2
    head, whole = _snap_head(text, half)
    tail = _snap_tail(text, half)
    if not tail or len(head) + len(tail) >= len(text):
        head, whole = _snap_head(text, budget)
        return head, "", whole, head
    omitted = len(text) - len(head) - len(tail)
    sep = f"\n... ({omitted:,} characters omitted) ...\n"
    sample = f"{head}{sep}{tail}"
    if len(sample) > budget:
        excess = len(sample) - budget
        trim_tail = min(excess, max(0, len(tail) - 1))
        tail = tail[trim_tail:]
        omitted = len(text) - len(head) - len(tail)
        sep = f"\n... ({omitted:,} characters omitted) ...\n"
        sample = f"{head}{sep}{tail}"
        if len(sample) > budget:
            head, whole = _snap_head(text, budget)
            return head, "", whole, head
    return head, tail, whole, sample


def head_tail_preview(text: str, max_chars: int) -> str:
    """Bound ``text`` to ``max_chars`` preserving both its head and tail.

    Used for transcript/wire tool previews so large outputs retain both their opening
    context and closing lines (e.g. convergence summaries, final errors, exit lines)
    without writing multi-megabyte strings into persisted messages.
    """
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    _, _, _, sample = _head_tail_sample(text, max_chars)
    return sample.rstrip()


def bounded_model_tool_result(
    text: str,
    *,
    root: str | Path | None = None,
    session_id: str | None = None,
    room: ResultRoom | None = None,
) -> str:
    """The model-facing text of one tool result: whole, or head+tail plus a file for the rest.

    The harness does not decide what the agent needs from a big result. When it does not
    fit the result's room (``room``, else :func:`~clio_agent.tools.result_room.result_room`),
    the full result is written to the session's tool-output folder (the shell tool's spill
    folder, removed with the session) and the agent is told: how big it is, a head-and-tail
    sample, and where the rest is for it to explore (the reminder
    ``clio.reminder.result_spilled`` and its ``where`` pieces). The raw evidence itself is
    never rewritten.
    """

    room = room or result_room()
    if room.fits(text):
        return text
    path: Path | None = None
    unsaved = ""
    try:
        path = (
            _spill(text)
            if root is None and session_id is None
            else _spill(text, root=root, session_id=session_id)
        )
    except OSError as exc:
        logger.warning(
            "tool result spill failed reason=%s chars=%d error=%r",
            MODEL_TOOL_RESULT_SPILL_FAILED_REASON,
            len(text),
            exc,
        )
        trace.event(
            "TOOLS",
            "%s chars=%d error=%r",
            MODEL_TOOL_RESULT_SPILL_FAILED_REASON,
            len(text),
            exc,
        )
        unsaved = _say("result_spilled_unsaved", {"error": exc})

    outline = _outline(path)

    def note(head: str, whole: bool, shown_chars: int) -> str:
        where = unsaved if path is None else _continuation(path, head, whole)
        frame = {
            "tokens": f"{len(text) // CHARS_PER_TOKEN:,}",
            "chars": f"{len(text):,}",
            "shown": f"{shown_chars:,}",
            "where": where,
            "outline": outline,
        }
        return f"{RESULT_SPILLED_MARKER} {_say(RESULT_SPILLED_SOURCE, frame)}"

    if outline and len(note(text, True, len(text))) + 2 > room.chars:
        # The whole note must fit the room: a structure that does not is left out.
        trace.event("TOOLS", "%s room_chars=%d", RESULT_OUTLINE_OMITTED_REASON, room.chars)
        outline = ""
    # The sample is small: it shows both ends of the data, and the agent explores
    # the file for the rest. Reserve the longest note, then cut the sample to fit.
    sample_budget = min(spilled_sample_chars(), room.chars - len(note(text, True, len(text))) - 2)
    head, tail, whole, sample_text = _head_tail_sample(text, max(0, sample_budget))
    shown_chars = len(head) + len(tail)
    projection = f"{note(head, whole, shown_chars)}\n\n{sample_text}"
    from clio_agent import injections  # noqa: PLC0415

    # Record the spill notice (path, size, outline) without duplicating the
    # head/tail sample that is already returned in the tool_result itself.
    injections.note(RESULT_SPILLED_SOURCE, note(head, whole, shown_chars))
    return projection


def spilled_sample_chars() -> int:
    """Characters of a spilled result shown as a sample (``tools.spilled_sample_chars``)."""
    from clio_agent import conf  # noqa: PLC0415

    value = conf.resolve(
        "tools.spilled_sample_chars",
        env="CLIO_TOOLS_SPILLED_SAMPLE_CHARS",
        default=2_000,
        cast=conf.as_int,
    )
    if value < 0:
        raise ValueError(f"tools.spilled_sample_chars must be at least 0, not {value}")
    return value


def _outline(path: Path | None) -> str:
    """The structure of a result saved as JSON, so the agent can query it; else empty."""
    if path is None or path.suffix != ".json":
        return ""
    try:
        return json_outline(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        trace.event("TOOLS", "%s error=%r", RESULT_OUTLINE_UNREADABLE_REASON, exc)
        return ""


def _continuation(path: Path, head: str, whole: bool) -> str:
    """Where the rest is and how to read on: the exact next read, or a search for JSON."""
    if path.suffix == ".json":
        return _say("result_spilled_json", {"path": path})
    # The line after the head's last whole line (a last line cut short is read again).
    offset = head.count("\n") + (2 if whole else 1)
    return _say("result_spilled_read_on", {"path": path, "offset": offset})


def _json_pages(text: str) -> str | None:
    """``text`` as indented JSON (one value a line, so it can be paged and searched line
    by line), or ``None`` when it is not JSON."""
    if text.lstrip()[:1] not in ("{", "["):
        return None
    try:
        return json.dumps(json.loads(text), indent=1, ensure_ascii=False)
    except ValueError:
        return None


def save_tool_binary(
    data: bytes,
    *,
    mime_type: str = "",
    root: str | Path | None = None,
    session_id: str | None = None,
) -> Path:
    """Save binary tool output (image, audio, blob) to the session's tool-output folder.

    Returns the file path so transcript ``content_blocks`` carry a file reference
    rather than inline base64 bytes.

    Raises:
        OSError: The file could not be written.
    """
    import mimetypes  # noqa: PLC0415

    from clio_agent.tools.execution import get_active_tool_workspace_root  # noqa: PLC0415
    from clio_agent.tools.servers.shell_spill_store import (  # noqa: PLC0415
        active_session_id,
        spill_directory,
    )

    ext = ""
    if mime_type:
        base_mime = mime_type.split(";", 1)[0].strip().lower()
        ext = mimetypes.guess_extension(base_mime) or ""
    if not ext or ext == ".jpe":
        ext = ".jpg" if ext == ".jpe" else ".bin"
    resolved_root = root or get_active_tool_workspace_root() or str(Path.cwd())
    folder = spill_directory(resolved_root, session_id=session_id or active_session_id())
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"media-{uuid.uuid4().hex[:12]}{ext}"
    path.write_bytes(data)
    return path


def save_tool_output(text: str) -> Path:
    """Save ``text`` whole to the current session's tool-output folder; return the file.

    For a tool that sizes its own result and puts what does not fit in a file it names
    (the same folder, kept and removed with the session, as an oversize result).

    Raises:
        OSError: The file could not be written.
    """
    return _spill(text)


def _spill(text: str, *, root: str | Path | None = None, session_id: str | None = None) -> Path:
    """Write ``text`` to the session's tool-output folder; return the file.

    A JSON result is saved indented (``.json``): as one line, the rest of a long line
    could not be read on with the file tools' line limits. Anything else is saved as
    given (``.txt``).
    """
    from clio_agent.tools.execution import get_active_tool_workspace_root  # noqa: PLC0415
    from clio_agent.tools.servers.shell_spill_store import (  # noqa: PLC0415
        active_session_id,
        spill_directory,
    )

    root = root or get_active_tool_workspace_root() or str(Path.cwd())
    folder = spill_directory(root, session_id=session_id or active_session_id())
    folder.mkdir(parents=True, exist_ok=True)
    pages = _json_pages(text)
    path = folder / f"result-{uuid.uuid4().hex[:12]}{'.json' if pages is not None else '.txt'}"
    path.write_text(text if pages is None else pages, encoding="utf-8")
    return path
