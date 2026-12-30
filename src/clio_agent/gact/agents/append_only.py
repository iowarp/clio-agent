"""The agent loop's conversation as it only grows, for a model that takes changes appended.

The first request of a scope records its *head*: the system prompt and every tool the agent has,
those it finds with ``search_tools`` marked as deferred. Each later request of the scope sends
that head (:mod:`clio_agent.lm.append_only_wire`), whatever the turn's own prompt and tool list
say by then. What differs is recorded where it is first sent, as one more message of the
conversation:

* a tool the loop lists now, by its name when the head has it, else by its definition;
* a tool the loop lists no longer;
* the parts of the system prompt that changed;
* the text of a skill that changed after the agent read it.

Both are segments of the scope's context plane, so a fork, a restart and a rewind keep them with
the messages they belong to. What the model was told is read back from them: a compaction that
folds a change away leaves the difference to be told again.

A model that does not take such messages gets the current prompt and tools, as before.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from clio_agent.lm import append_only_wire as wire
from clio_agent.runtime import trace

#: The segment kind of the head. It is no part of the context, so a compaction leaves it.
HEAD_KIND = "request_head"
#: The source of a change, as the context view shows it.
CHANGE_SOURCE = "request_change"
SKILL_SOURCE = "skill_changed"


def applies(lm: Any) -> bool:
    """Whether requests of ``lm`` are sent in the append-only form."""

    return bool(getattr(lm, "_clio_append_only", False))


# --------------------------------------------------------------------------- #
# what the loop calls
# --------------------------------------------------------------------------- #


def bind(loop: Any) -> None:
    """Have the loop's recorder keep what the model was sent, when its model needs that."""

    loop.recorder.append_only = applies(loop.lm)


def record_changes(loop: Any) -> None:
    """Record what the next request changes, before it is built and once its input is in."""

    bind(loop)
    if not applies(loop.lm):
        return
    segments = _segments(loop)
    head = _head(segments)
    if head is None or _new_beginning(head, segments, loop.system):
        stale = [s.id for s in segments if _change(s) is not None]
        if stale:
            loop.arc.delete_segments(loop.session, loop.scope, stale)
        _write_head(loop)
        return
    change = _difference(loop, head.content, segments)
    if change:
        text = _said(change)
        loop.recorder.note({"text": text, "source": CHANGE_SOURCE, "change": change}, loop.step)
        trace.event("LM", "%s scope=%s %s", CHANGE_SOURCE, loop.scope, text.splitlines()[0])
    _tell_skills(loop, segments)


def carry(loop: Any, request: Any) -> Any:
    """``request`` with the head of the loop's scope."""

    import dataclasses  # noqa: PLC0415

    head = _head(_segments(loop)) if applies(loop.lm) else None
    if head is None:
        return request
    return dataclasses.replace(request, config=wire.with_head(request.config, head.content))


# --------------------------------------------------------------------------- #
# what the context reader calls
# --------------------------------------------------------------------------- #


def without_folded_thoughts(segments: Sequence[Any]) -> list[Any]:
    """The segments with no thought from before the newest compaction.

    A step the compaction kept word for word was thought of after messages that are gone, so
    its thoughts are no longer valid; the step itself stays.
    """

    import msgspec  # noqa: PLC0415

    folded = _folded_at(segments)
    return [
        msgspec.structs.replace(s, content={**s.content, "thinking": []})
        if s.kind == "thought" and s.logical_time < folded and s.content.get("thinking")
        else s
        for s in segments
    ]


def _folded_at(segments: Iterable[Any]) -> int:
    """When the newest compaction was; ``-1`` without one."""

    return max((s.logical_time for s in segments if s.kind == "summary"), default=-1)


def fork_context(arc: Any, session: str, source: str, scope: str) -> list[Any]:
    """The context of ``source`` for a copy of it in ``scope``, which gets the head too.

    The copy's times are new, so what a compaction made invalid is left out here.
    """

    head = _head(arc.context_view(session, source).segments)
    context = list(arc.render_working_set(session, source))
    if head is None:
        return context
    arc.append_segment(session, scope, HEAD_KIND, head.content, step=-1, token_count=0)
    return without_folded_thoughts(context)


# --------------------------------------------------------------------------- #
# the head
# --------------------------------------------------------------------------- #


def _segments(loop: Any) -> Sequence[Any]:
    return loop.arc.context_view(loop.session, loop.scope).segments


def _head(segments: Iterable[Any]) -> Any:
    found = None
    for segment in segments:
        found = segment if segment.kind == HEAD_KIND else found
    return found


def _new_beginning(head: Any, segments: Sequence[Any], system: str) -> bool:
    """Whether this is the first request after a compaction, and its prompt is another.

    No thought from before is sent any more, so the prompt may be the current one again. With
    the same prompt the head stays, and the provider's cache of it with it.
    """

    folded = _folded_at(segments)
    thought_since = any(s.kind == "thought" and s.logical_time > folded for s in segments)
    return folded > head.logical_time and not thought_since and head.content.get("system") != system


def _write_head(loop: Any) -> None:
    listed = {tool.name: _definition(tool) for tool in loop.tools}
    tools = list(listed.values())
    if tools:  # an agent that lists no tool has none to load either
        code_only = frozenset(getattr(loop.agent, "_clio_code_only", ()) or ())
        tools += [
            {**_definition(tool), "defer_loading": True}
            for tool in _function_tools(loop.agent.tools)
            if tool.name not in listed and tool.name not in code_only
        ]
    content = {"system": loop.system, "tools": tools}
    loop.recorder.write_head(HEAD_KIND, content)


def _function_tools(tools: Mapping[str, Any]) -> list[Any]:
    from clio_agent.gact.agents.clio_react import _function_tool  # noqa: PLC0415

    return [_function_tool(tool) for tool in tools.values()]


def _definition(tool: Any) -> dict[str, Any]:
    made = {"name": tool.name, "input_schema": tool.parameters}
    if tool.description:
        made["description"] = tool.description
    return json.loads(json.dumps(made))


# --------------------------------------------------------------------------- #
# the difference
# --------------------------------------------------------------------------- #


def _change(segment: Any) -> dict[str, Any] | None:
    return segment.content.get("change") if segment.kind == "user" else None


def _difference(loop: Any, head: Mapping[str, Any], segments: Sequence[Any]) -> dict[str, Any]:
    """What the model has not been told of the loop's prompt and tools."""

    declared = {tool["name"]: tool for tool in head["tools"]}
    offered = {n: t for n, t in declared.items() if not t.get("defer_loading")}
    redefined: set[str] = set()  # its name alone would not say which definition is meant
    told = _digest(head["system"])
    for change in filter(None, map(_change, segments)):
        told = change.get("instructions_digest") or told
        for row in change.get("add") or ():
            offered[_name(row)] = row.get("definition") or _plain(declared[row["name"]])
            redefined |= {_name(row)} if "definition" in row else set()
        for name in change.get("remove") or ():
            offered.pop(name, None)
    wanted = {tool.name: _definition(tool) for tool in loop.tools}
    add: list[dict[str, Any]] = []
    for name, definition in wanted.items():
        if offered.get(name) == definition:
            continue
        known = name not in redefined and _plain(declared.get(name) or {}) == definition
        add.append({"name": name} if known else {"definition": definition})
    made: dict[str, Any] = {}
    if add:
        made["add"] = add
    if gone := [name for name in offered if name not in wanted]:
        made["remove"] = gone
    if (now := _digest(loop.system)) != told:
        if text := changed_instructions(str(head["system"]), loop.system):
            made["instructions"], made["instructions_digest"] = text, now
    return made


def _plain(tool: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in tool.items() if key != "defer_loading"}


def _name(row: Mapping[str, Any]) -> str:
    return str(row.get("name") or row["definition"]["name"])


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _said(change: Mapping[str, Any]) -> str:
    lines = []
    if added := [_name(row) for row in change.get("add") or ()]:
        lines.append(f"Tools you can call from here on: {', '.join(added)}.")
    if removed := change.get("remove"):
        lines.append(f"Tools you can no longer call: {', '.join(removed)}.")
    if change.get("instructions"):
        lines.append("Some of your instructions changed.")
    return "\n".join(lines)


#: Where a piece of a prompt starts: after an empty line, at a heading, at an item of a list.
_PIECE = re.compile(r"\n(?:[ \t]*\n)+|\n(?=#{1,6} |- |\* |\d+\. )")


def _pieces(text: str) -> list[tuple[str, str]]:
    """The paragraphs and list items of a prompt, each with the heading it is under."""

    made: list[tuple[str, str]] = []
    heading = ""
    for piece in _PIECE.split(text):
        if not piece.strip():
            continue
        heading = piece.strip() if piece.startswith("#") else heading
        made.append((heading, piece.rstrip()))
    return made


def _under_headings(pieces: Iterable[tuple[str, str]]) -> str:
    lines: list[str] = []
    under = ""
    for heading, piece in pieces:
        if heading and heading != under and piece.strip() != heading:
            lines.append(heading)
        under = heading
        lines.append(piece)
    return "\n\n".join(lines)


def changed_instructions(began: str, now: str) -> str:
    """How the system prompt ``now`` differs from the one the conversation ``began`` with.

    The paragraphs and list items that came and those that went, or the whole prompt when that
    is shorter. Each such text is complete on its own, so the newest one stands for all before
    it. ``""`` when only the order or the spacing differs.
    """

    old, new = Counter(_pieces(began)), Counter(_pieces(now))
    came = [piece for piece in dict.fromkeys(_pieces(now)) if new[piece] > old[piece]]
    went = [piece for piece in dict.fromkeys(_pieces(began)) if old[piece] > new[piece]]
    if began == now:
        return "Your instructions are again the ones this conversation began with."
    if not came and not went:
        return ""
    parts = [
        "Your instructions changed. This is how they differ from the ones this conversation "
        "began with; it takes the place of any such note before it."
    ]
    if went:
        parts.append(f"This no longer applies:\n\n{_under_headings(went)}")
    if came:
        parts.append(f"This applies from here on:\n\n{_under_headings(came)}")
    text = "\n\n".join(parts)
    if len(text) < len(now):
        return text
    return (
        "Your instructions changed. These take the place of the ones this conversation began "
        f"with:\n\n{now}"
    )


# --------------------------------------------------------------------------- #
# skills
# --------------------------------------------------------------------------- #


def _tell_skills(loop: Any, segments: Sequence[Any]) -> None:
    """Tell the model of a skill it read whose text is another now.

    The result it read stays as it was sent. Every other model is shown the current text there
    (:mod:`clio_agent.gact.agents.context_reader`).
    """

    from clio_agent.gact.agents.context_reader import skill_reads  # noqa: PLC0415

    told = {
        s.content.get("skill_id"): s.content.get("digest")
        for s in segments
        if s.kind == "user" and s.content.get("source") == SKILL_SOURCE
    }
    for skill_id, read in skill_reads(segments).items():
        current = loop.recorder.current_skill(skill_id)
        if not current or told.get(skill_id, _digest(read)) == _digest(current):
            continue
        text = f"The skill {skill_id} changed after you read it. This is its text now:\n\n{current}"
        row = {"text": text, "source": SKILL_SOURCE, "skill_id": skill_id}
        loop.recorder.note({**row, "digest": _digest(current)}, loop.step)


__all__ = [
    "CHANGE_SOURCE",
    "HEAD_KIND",
    "applies",
    "bind",
    "carry",
    "changed_instructions",
    "fork_context",
    "record_changes",
    "without_folded_thoughts",
]
