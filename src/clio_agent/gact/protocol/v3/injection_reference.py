"""Transcript list previews for injections (v3) and large parts (v2).

On list reads (``GET /v1/sessions/{sid}/messages``), large injection text and
bulky compaction metadata (such as the full ``system_prompt``) are served as
compact previews with a ``body`` reference pointing to the on-demand fetch
endpoint (``GET /v1/sessions/{sid}/injections``).  Repeated identical
injections within the same message are collapsed on the list wire.

On v2 list reads (clients without ``X-GACT-Version: 0.3``), large
``tool_result`` outputs, ``tool_call`` inputs, and ``injection`` parts are
likewise bounded to previews with on-demand fetch references, while the full
record remains intact on disk and via single-message / body endpoints.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.gact.protocol.v3.tool_reference import (
    INPUT_VALUE_CHARS,
    TOOL_INLINE_CHARS,
    _bounded_input,
    approximate_chars,
    inline_boundary,
)

#: An injection's text or metadata field larger than this is deferred by reference.
INJECTION_INLINE_CHARS = TOOL_INLINE_CHARS


def _trim_metadata(metadata: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """Keep compact metadata fields (counts/ids) and defer bulky strings (e.g. system_prompt)."""

    kept: dict[str, Any] = {}
    deferred = False
    for key, value in metadata.items():
        if isinstance(value, str) and len(value) > INJECTION_INLINE_CHARS:
            deferred = True
            continue
        if approximate_chars(value, INJECTION_INLINE_CHARS) > INJECTION_INLINE_CHARS:
            deferred = True
            continue
        kept[key] = value
    return kept, deferred


def dedup_v3_injection_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse duplicate identical injection blocks within one projected message."""

    seen: set[tuple[str, str, str]] = set()
    kept: list[dict[str, Any]] = []
    for block in blocks:
        if block.get("type") != "injection":
            kept.append(block)
            continue
        key = (
            str(block.get("source") or ""),
            str(block.get("call_id") or ""),
            str(block.get("text") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        kept.append(block)
    return kept


def injection_reference(block: dict[str, Any], message_id: str) -> dict[str, Any]:
    """One v3 injection block: inline when small, else preview + body reference."""

    if block.get("type") != "injection":
        return block
    row = dict(block)
    deferred = False
    text = str(row.get("text") or "")
    if len(text) > INJECTION_INLINE_CHARS:
        row["text"] = text[:INJECTION_INLINE_CHARS]
        row["text_truncated"] = True
        row["text_chars"] = len(text)
        deferred = True
    metadata = row.get("metadata")
    if isinstance(metadata, Mapping) and (
        approximate_chars(metadata, INJECTION_INLINE_CHARS) > INJECTION_INLINE_CHARS
    ):
        trimmed, meta_deferred = _trim_metadata(metadata)
        if meta_deferred:
            if trimmed:
                row["metadata"] = trimmed
            else:
                row.pop("metadata", None)
            row["metadata_truncated"] = True
            deferred = True
    if deferred:
        row["body"] = {"message_id": message_id}
    return row


def _bounded_child_parts(children: list[Any]) -> list[Any]:
    """The leading child parts that fit the inline budget, the last one's text cut to fit."""

    budget = TOOL_INLINE_CHARS
    kept: list[Any] = []
    for child in children:
        if budget <= 0:
            break
        text = child.get("text") if isinstance(child, Mapping) else None
        if isinstance(text, str):
            row = {**child, "text": text[:budget]}
            budget -= len(text)
            kept.append(row)
            continue
        size = approximate_chars(child, budget)
        if size > budget:
            break
        budget -= size
        kept.append(child)
    return kept


def _bound_v2_part(part: Mapping[str, Any], session_id: str, message_id: str) -> dict[str, Any]:
    part_type = str(part.get("type") or "")
    if part_type == "injection":
        row = dict(part)
        deferred = False
        text = str(row.get("text") or "")
        if len(text) > INJECTION_INLINE_CHARS:
            row["text"] = text[:INJECTION_INLINE_CHARS]
            row["truncated"] = True
            row["full_chars"] = len(text)
            deferred = True
        metadata = row.get("metadata")
        if isinstance(metadata, Mapping) and (
            approximate_chars(metadata, INJECTION_INLINE_CHARS) > INJECTION_INLINE_CHARS
        ):
            trimmed, meta_deferred = _trim_metadata(metadata)
            if meta_deferred:
                if trimmed:
                    row["metadata"] = trimmed
                else:
                    row.pop("metadata", None)
                row["metadata_truncated"] = True
                deferred = True
        if deferred:
            part_id = str(row.get("id") or "")
            row["body"] = {
                "message_id": message_id,
                "url": f"/v1/sessions/{session_id}/injections?ids={part_id}&message_id={message_id}",
            }
        return row

    if part_type == "tool_result":
        row = dict(part)
        deferred = False
        for field_name in ("content", "output"):
            val = row.get(field_name)
            if isinstance(val, str) and len(val) > TOOL_INLINE_CHARS:
                row[field_name] = val[:TOOL_INLINE_CHARS]
                row["truncated"] = True
                row["full_chars"] = max(int(row.get("full_chars") or 0), len(val))
                deferred = True
            elif isinstance(val, list) and approximate_chars(val, TOOL_INLINE_CHARS) > (
                TOOL_INLINE_CHARS
            ):
                # ``content`` is a list of parts on the wire; the preview stays one.
                row[field_name] = _bounded_child_parts(val)
                row["truncated"] = True
                row["full_chars"] = max(int(row.get("full_chars") or 0), approximate_chars(val))
                deferred = True
            elif val is not None and approximate_chars(val, TOOL_INLINE_CHARS) > TOOL_INLINE_CHARS:
                row[field_name] = str(val)[:TOOL_INLINE_CHARS]
                row["truncated"] = True
                row["full_chars"] = max(int(row.get("full_chars") or 0), approximate_chars(val))
                deferred = True
        presentation = row.get("presentation")
        if (
            isinstance(presentation, Mapping)
            and approximate_chars(presentation, TOOL_INLINE_CHARS) > TOOL_INLINE_CHARS
        ):
            from clio_agent.gact.protocol.v3.tool_reference import _presentation_header

            row["presentation"] = _presentation_header(presentation)
            row["presentation_truncated"] = True
            deferred = True
        structured = row.get("structured_content")
        if (
            structured is not None
            and approximate_chars(structured, TOOL_INLINE_CHARS) > TOOL_INLINE_CHARS
        ):
            # What the sandbox did is said on the call's row, before anyone opens it.
            if boundary := inline_boundary(structured):
                row["structured_content"] = {"boundary": boundary}
            else:
                row.pop("structured_content", None)
            row["structured_content_truncated"] = True
            deferred = True
        metadata = row.get("metadata")
        if isinstance(metadata, Mapping) and (
            approximate_chars(metadata, TOOL_INLINE_CHARS) > TOOL_INLINE_CHARS
        ):
            trimmed, meta_deferred = _trim_metadata(metadata)
            if meta_deferred:
                if trimmed:
                    row["metadata"] = trimmed
                else:
                    row.pop("metadata", None)
                row["metadata_truncated"] = True
                deferred = True
        if deferred:
            call_id = str(row.get("call_id") or row.get("id") or "")
            row["body"] = {
                "message_id": message_id,
                "url": f"/v1/sessions/{session_id}/tools?ids={call_id}&message_id={message_id}",
            }
        return row

    if part_type == "tool_call":
        raw_input = part.get("input")
        bounded_input, cut = _bounded_input(raw_input)
        if not cut:
            return dict(part)
        row = dict(part)
        row["input"] = bounded_input
        row["input_truncated"] = True
        call_id = str(row.get("call_id") or row.get("id") or "")
        row["body"] = {
            "message_id": message_id,
            "url": f"/v1/sessions/{session_id}/tools?ids={call_id}&message_id={message_id}",
        }
        return row

    return dict(part)


def bound_v2_message_wire(wire: dict[str, Any], session_id: str) -> dict[str, Any]:
    """Return a bounded copy of a v2 wire message for list reads."""

    raw_parts = wire.get("parts")
    if not isinstance(raw_parts, list) or not raw_parts:
        return wire
    message_id = str(wire.get("id") or "")
    seen_injections: set[tuple[str, str, str]] = set()
    bounded_parts: list[Any] = []
    for part in raw_parts:
        if not isinstance(part, Mapping):
            bounded_parts.append(part)
            continue
        if part.get("type") == "injection":
            meta = part.get("metadata")
            call_id = str(meta.get("call_id") or "") if isinstance(meta, Mapping) else ""
            key = (
                str(part.get("source") or ""),
                call_id,
                str(part.get("text") or ""),
            )
            if key in seen_injections:
                continue
            seen_injections.add(key)
        bounded_parts.append(_bound_v2_part(part, session_id, message_id))
    result = {**wire, "parts": bounded_parts}
    msg_meta = result.get("metadata")
    if isinstance(msg_meta, Mapping) and (
        approximate_chars(msg_meta, TOOL_INLINE_CHARS * 4) > TOOL_INLINE_CHARS * 4
    ):
        trimmed_meta, meta_deferred = _trim_metadata(msg_meta)
        if meta_deferred:
            result["metadata"] = {
                **trimmed_meta,
                "metadata_truncated": True,
                "full_message_url": f"/v1/sessions/{session_id}/messages/{message_id}",
            }
    return result


__all__ = [
    "INJECTION_INLINE_CHARS",
    "INPUT_VALUE_CHARS",
    "bound_v2_message_wire",
    "dedup_v3_injection_blocks",
    "injection_reference",
]
