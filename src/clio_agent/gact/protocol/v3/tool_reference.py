"""The transcript list's tool rows: small bodies inline, the rest by reference.

One assistant message holds a whole turn, so a page of a few messages can hold
thousands of tool calls. The list carries what a row's header needs (name,
title, state, timing, input, the presentation's header fields and the subject
and link blocks); a larger output or presentation is read on demand from the
tool route (``GET /v1/sessions/{sid}/tools``), which projects the same row whole.
Nothing is cut from the record: the reference names where the whole body is.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from typing import Any

from clio_agent import conf
from clio_agent.gact.evidence import _bounded_tool_call_result

#: A tool's output or presentation larger than this (in characters) is not inlined.
TOOL_INLINE_CHARS = 1024
#: A list row's input string longer than this is cut; the body has it whole.
INPUT_VALUE_CHARS = 512
#: The list page's default size bound, in characters of projected rows.
DEFAULT_PAGE_CHARS = 1024 * 1024
_HEADER_FIELDS = ("action", "subject", "status", "summary", "diagnostic")


def transcript_page_chars() -> int:
    """The list page's size bound; at least one message is always served."""

    return max(
        1,
        conf.resolve(
            "limits.transcript_page_chars",
            env="CLIO_TRANSCRIPT_PAGE_CHARS",
            default=DEFAULT_PAGE_CHARS,
            cast=conf.as_int,
        ),
    )


def approximate_chars(value: Any, limit: int | None = None) -> int:
    """A cheap size estimate of a JSON value; stops counting past ``limit``."""

    total = 0
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            total += len(item) + 2
        elif isinstance(item, Mapping):
            total += 2
            for key, child in item.items():
                total += len(str(key)) + 4
                stack.append(child)
        elif isinstance(item, list | tuple):
            total += 2 + len(item)
            stack.extend(item)
        else:
            total += 8
        if limit is not None and total > limit:
            return total
    return total


def inline_boundary(output: Any) -> Mapping[str, Any] | None:
    """What the sandbox did to the call of a large ``output``: its row says it before it is opened."""

    held = output.get("structuredContent", output) if isinstance(output, Mapping) else None
    boundary = held.get("boundary") if isinstance(held, Mapping) else None
    if not isinstance(boundary, Mapping) or not boundary:
        return None
    return boundary if approximate_chars(boundary, TOOL_INLINE_CHARS) <= TOOL_INLINE_CHARS else None


def _bounded_input(value: Any) -> tuple[Any, bool]:
    if isinstance(value, str):
        return (
            (value[:INPUT_VALUE_CHARS], True) if len(value) > INPUT_VALUE_CHARS else (value, False)
        )
    if isinstance(value, Mapping):
        cut = False
        bounded: dict[str, Any] = {}
        for key, child in value.items():
            bounded[key], child_cut = _bounded_input(child)
            cut = cut or child_cut
        return (bounded, True) if cut else (value, False)
    if isinstance(value, list):
        rows = [_bounded_input(child) for child in value]
        return ([row for row, _cut in rows], True) if any(c for _r, c in rows) else (value, False)
    return value, False


def _presentation_header(presentation: Mapping[str, Any]) -> dict[str, Any]:
    subject = presentation.get("subject")
    return {
        **{key: presentation[key] for key in _HEADER_FIELDS if key in presentation},
        "summary": str(presentation.get("summary") or ""),
        "blocks": [
            block
            for block in presentation.get("blocks") or []
            if isinstance(block, Mapping)
            and (block.get("id") == subject or block.get("type") == "link")
        ],
    }


def tool_reference(tool: dict[str, Any], message_id: str) -> dict[str, Any]:
    """One list row: its output and presentation inline when small, else by reference."""

    output = tool.get("output")
    presentation = tool.get("presentation")
    row = dict(tool)
    deferred = False
    if approximate_chars(output, TOOL_INLINE_CHARS) <= TOOL_INLINE_CHARS:
        row["output"] = _bounded_tool_call_result(output)
    else:
        row.pop("output", None)
        if boundary := inline_boundary(output):
            row["output"] = {"structuredContent": {"boundary": boundary}}
        deferred = True
    if (
        isinstance(presentation, Mapping)
        and approximate_chars(presentation, TOOL_INLINE_CHARS) > TOOL_INLINE_CHARS
    ):
        row["presentation"] = _presentation_header(presentation)
        deferred = True
    if deferred:
        bound_input(row)
        row["body"] = {"message_id": message_id}
    return row


def bound_input(row: dict[str, Any]) -> dict[str, Any]:
    """Cut a referenced row's long input strings; its body has them whole."""

    bounded, cut = _bounded_input(row.get("input"))
    if cut:
        row["input"] = bounded
        row["input_truncated"] = True
    return row


def stamp_body_revisions(tools: Iterable[dict[str, Any]]) -> None:
    """Name each referenced body's version, so a client re-reads only a changed one."""

    for tool in tools:
        body = tool.get("body")
        if not isinstance(body, dict):
            continue
        execution = tool.get("execution_task")
        execution = execution if isinstance(execution, Mapping) else {}
        facts = (
            tool.get("state"),
            tool.get("completed_at"),
            tool.get("duration_ms"),
            execution.get("status"),
            execution.get("updated_at"),
            execution.get("result_sha256"),
        )
        body["revision"] = hashlib.sha256(repr(facts).encode()).hexdigest()[:16]


__all__ = [
    "DEFAULT_PAGE_CHARS",
    "INPUT_VALUE_CHARS",
    "TOOL_INLINE_CHARS",
    "approximate_chars",
    "bound_input",
    "inline_boundary",
    "stamp_body_revisions",
    "tool_reference",
    "transcript_page_chars",
]
