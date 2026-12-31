"""Where the time of a turn went, and what the model wrote twice.

A correct result says nothing about how it was reached. :func:`build_timeline` reads what
a conversation already records (its messages, and the ``lm.call`` events of its trace when
they are given) and lays every turn out as steps: how long the model worked and how much it
wrote, each tool call with its time and the size of what went in and came out, the waits
for a person and for other agents. The summary names what a reader of results alone does
not see: the largest arguments, an argument that repeats most of an earlier one, and a tool
called again at once with nearly the same input.

It keeps no state and reads no clock, so the same record always gives the same timeline. It
serves ``GET /v1/sessions/{sid}/timeline``, and ``scripts/turn_timeline.py`` prints it for a
live conversation or a saved record.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

__all__ = ["build_timeline", "render_timeline"]

Interval = tuple[float, float]

#: Tools whose running time is a person's: they return when the person has answered.
PERSON_TOOLS = frozenset({"ask_user", "plan_exit"})
#: Tools whose running time is other agents' work.
AGENT_TOOLS = frozenset(
    {"spawn_agent_task", "spawn_agents_parallel", "wait_tasks", "run_flow", "run_workflow"}
)
#: An argument shorter than this is never reported as a repeat of another.
REPEAT_MIN_CHARS = 400
#: The part of an argument an earlier argument must hold to be reported.
REPEAT_SHARE = 0.5
#: Two calls of one tool this close, with inputs this alike, are one call made twice.
AGAIN_WITHIN_S = 30.0
AGAIN_ALIKE = 0.9
_AGAIN_COMPARED_CHARS = 4000
_LARGEST = 5
#: Words in a row that must match for a passage to count as written before.
_RUN = 8
_WORD = re.compile(r"\w+|[^\w\s]")


@dataclass
class _Call:
    """One tool call of the record, with its times in epoch seconds."""

    id: str
    tool: str
    step_id: str
    parent_id: str
    text: str
    chars: int
    cut: bool
    at_least: bool
    label: str
    began: float
    ended: float | None = None
    result_chars: int = 0
    failed: bool = False
    waits: list[Interval] = field(default_factory=list)

    @property
    def opened(self) -> float:
        """When the call was made: an approval can be asked before the tool starts."""
        return min([self.began, *(start for start, _ in self.waits)])


@dataclass
class _Step:
    """One answer of the model: what it wrote and the calls it made."""

    id: str = ""
    text_chars: int = 0
    calls: list[_Call] = field(default_factory=list)
    model: Interval | None = None
    recorded: bool = False
    first_token_s: float | None = None
    tokens: int | None = None


def _epoch(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _merged(intervals: Iterable[Interval]) -> list[Interval]:
    merged: list[Interval] = []
    for start, end in sorted(pair for pair in intervals if pair[1] > pair[0]):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _without(intervals: Iterable[Interval], taken: Iterable[Interval]) -> list[Interval]:
    """``intervals`` less every moment in ``taken``."""
    left = _merged(intervals)
    for low, high in _merged(taken):
        left = [
            piece
            for start, end in left
            for piece in ((start, min(end, low)), (max(start, high), end))
            if piece[1] > piece[0]
        ]
    return left


def _seconds(intervals: Iterable[Interval]) -> float:
    return round(sum(end - start for start, end in _merged(intervals)), 1)


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, Sequence):
        for item in value:
            yield from _strings(item)
    elif value is not None:
        yield str(value)


def _argument(part: Mapping[str, Any]) -> tuple[str, int, bool]:
    """A call's argument as text, its size in characters, and whether the record cut it.

    A message list names the size of an argument it cut as a whole; of one whose long texts
    it cut, only what is left is known, so its size is the least it can have been.
    """
    given = part.get("input") or {}
    if part.get("input_truncated") and isinstance(given, Mapping) and "original_chars" in given:
        return str(given.get("preview") or ""), int(given["original_chars"]), True
    text = json.dumps(given, ensure_ascii=False) if given else ""
    return "\n".join(_strings(given)), len(text), bool(part.get("input_truncated"))


def _label(given: Any) -> str:
    """The shortest thing that tells this call from another: the first short text given."""
    if not isinstance(given, Mapping) or "original_chars" in given:
        return ""
    for key in ("name", "plugin", "path", "file_path", "filepath", "surface_id", "label"):
        if isinstance(value := given.get(key), str) and value.strip():
            return value.strip()[:80]
    texts = (value.strip() for value in given.values() if isinstance(value, str))
    first = next((text for text in texts if text), "")
    return " ".join(first.split())[:80]


def _result_chars(part: Mapping[str, Any]) -> int:
    if part.get("full_chars"):
        return int(part["full_chars"])
    content = part.get("content")
    if isinstance(content, str):
        return len(content)
    blocks = content if isinstance(content, Sequence) else []
    return sum(len(str(b.get("text") or "")) for b in blocks if isinstance(b, Mapping))


def _waits(part: Mapping[str, Any]) -> list[Interval]:
    metadata = part.get("metadata") or {}
    rows = part.get("approval_waits") or metadata.get("approval_waits") or []
    pairs = ((_epoch(r.get("opened_at")), _epoch(r.get("answered_at"))) for r in rows)
    return [(start, end) for start, end in pairs if start is not None and end is not None]


def _steps(message: Mapping[str, Any]) -> tuple[list[_Step], list[_Call]]:
    """The message's steps in order, and the calls a script made inside another call."""
    steps: list[_Step] = []
    calls: dict[str, _Call] = {}
    nested: list[_Call] = []
    written = 0
    for part in message.get("parts") or []:
        kind, metadata = part.get("type"), part.get("metadata") or {}
        call_id = str(part.get("call_id") or "")
        if kind in {"text", "thinking"}:
            written += len(part.get("text") or "")
        elif kind == "tool_call":
            began = _epoch(metadata.get("started_at"))
            if began is None:
                continue
            text, chars, cut = _argument(part)
            call = _Call(
                id=call_id,
                tool=str(part.get("tool_name") or ""),
                step_id=str(metadata.get("thought_step_id") or call_id),
                parent_id=str(metadata.get("parent_call_id") or ""),
                text=text,
                chars=chars,
                cut=cut,
                at_least=cut and "original_chars" not in part["input"],
                label=_label(part.get("input")),
                began=began,
            )
            calls[call_id] = call
            if call.parent_id:
                nested.append(call)
                continue
            step = next((row for row in steps if row.id == call.step_id), None)
            if step is None:
                step = _Step(id=call.step_id)
                steps.append(step)
            step.text_chars, written = step.text_chars + written, 0
            step.calls.append(call)
        elif kind == "tool_result" and (made := calls.get(call_id)) is not None:
            made.ended = _epoch(metadata.get("completed_at"))
            if made.ended is None and part.get("duration_ms"):
                made.ended = made.began + float(part["duration_ms"]) / 1000
            made.waits = _waits(part)
            made.result_chars = _result_chars(part)
            made.failed = bool(part.get("is_error"))
    if written:
        steps.append(_Step(text_chars=written))
    return steps, nested


def _model_calls(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The recorded model calls, oldest first, each with its interval."""
    rows: list[dict[str, Any]] = []
    for event in events:
        payload = event.get("payload") or {}
        began = _epoch(payload.get("started_at"))
        if event.get("event_type") != "lm.call" or began is None:
            continue
        usage, first = payload.get("usage") or {}, payload.get("ttft_ms")
        rows.append(
            {
                "turn_id": str(event.get("turn_id") or ""),
                "step_id": str(event.get("parent_span_id") or ""),
                "interval": (began, began + float(payload.get("duration_ms") or 0) / 1000),
                "first_token_s": round(first / 1000, 1) if first is not None else None,
                "tokens": usage.get("output_tokens"),
                "chars": int(payload.get("content_len") or 0)
                + int(payload.get("reasoning_len") or 0),
                "calls_tools": str(payload.get("finish_reason") or "").startswith("tool"),
            }
        )
    return sorted(rows, key=lambda row: row["interval"])


def _join_model(
    steps: list[_Step], recorded: list[dict[str, Any]], start: float, end: float
) -> list[_Step]:
    """Give each step the model's time: as recorded, else the gap in front of the step."""
    left = list(recorded)
    for step in steps:
        opened = min((call.opened for call in step.calls), default=end)
        exact = [row for row in left if row["step_id"] and row["step_id"] == step.id]
        before = [row for row in left if row["interval"][0] <= opened]
        tooled = [row for row in before if row["calls_tools"]] if step.calls else []
        found = next(iter(exact or list(reversed(tooled or before))), None)
        if found is not None:
            left.remove(found)
            step.model, step.recorded = found["interval"], True
            step.first_token_s, step.tokens = found["first_token_s"], found["tokens"]
            step.text_chars = step.text_chars or found["chars"]
    cursor = start
    for step in steps:
        opened = min((call.opened for call in step.calls), default=end)
        if step.model is None:
            step.model = (cursor, max(cursor, opened))
        cursor = max([cursor, step.model[1], *(call.ended or end for call in step.calls)])
    for row in left:  # a title, a summary, a retry, or an answer nothing was kept of
        steps.append(
            _Step(
                text_chars=row["chars"],
                model=row["interval"],
                recorded=True,
                first_token_s=row["first_token_s"],
                tokens=row["tokens"],
            )
        )
    return sorted(steps, key=lambda step: step.model or (start, start))


def _runs(text: str) -> tuple[list[str], set[int]]:
    words = _WORD.findall(text)
    count = max(1, len(words) - _RUN + 1)
    return words, {hash(tuple(words[i : i + _RUN])) for i in range(count)}


def _repeated_share(text: str, earlier: set[int]) -> float:
    """The part of ``text`` (0 to 1, by characters) that lies in runs of words of ``earlier``."""
    words = _WORD.findall(text)
    held = [False] * len(words)
    for i in range(max(1, len(words) - _RUN + 1)):
        if hash(tuple(words[i : i + _RUN])) in earlier:
            held[i : i + _RUN] = [True] * min(_RUN, len(words) - i)
    total = sum(map(len, words))
    return (
        sum(len(word) for word, seen in zip(words, held, strict=True) if seen) / total
        if total
        else 0.0
    )


def _repeats(typed: Sequence[tuple[_Step, _Call]], start: float) -> list[dict[str, Any]]:
    """Arguments the model wrote that mostly repeat an earlier one, in order."""
    found: list[dict[str, Any]] = []
    earlier: list[tuple[_Step, _Call, set[int]]] = []
    for step, call in typed:
        if call.chars < REPEAT_MIN_CHARS:
            continue
        _, runs = _runs(call.text)
        rows = [row for row in earlier if row[0] is not step]
        if rows:
            _, source, source_runs = max(rows, key=lambda row: len(runs & row[2]))
            share = _repeated_share(call.text, source_runs)
            if share >= REPEAT_SHARE:
                model = step.model or (0.0, 0.0)
                found.append(
                    {
                        "at_s": round(call.opened - start, 1),
                        "tool": call.tool,
                        "label": call.label,
                        "call_id": call.id,
                        "chars": call.chars,
                        "repeats_call_id": source.id,
                        "repeats_tool": source.tool,
                        "repeats_at_s": round(source.opened - start, 1),
                        "share": round(share, 3),
                        "compared_chars": len(call.text) if call.cut else call.chars,
                        "step_model_s": round(model[1] - model[0], 1),
                    }
                )
        earlier.append((step, call, runs))
    return found


def _again(
    typed: Sequence[tuple[_Step, _Call]], start: float, reported: set[str]
) -> list[dict[str, Any]]:
    """A tool called again at once, in a later step, with nearly the same input."""
    found: list[dict[str, Any]] = []
    last: dict[str, tuple[_Step, _Call]] = {}
    for step, call in typed:
        before = last.get(call.tool)
        last[call.tool] = (step, call)
        # A long argument written again is reported as that; one the record cut is unknown.
        if before is None or before[0] is step or call.cut or call.id in reported:
            continue
        gap = call.opened - (before[1].ended or before[1].opened)
        if gap > AGAIN_WITHIN_S:
            continue
        old, new = (row.text[:_AGAIN_COMPARED_CHARS] for row in (before[1], call))
        alike = 1.0 if old == new else difflib.SequenceMatcher(None, old, new, False).ratio()
        if alike >= AGAIN_ALIKE:
            found.append(
                {
                    "at_s": round(call.opened - start, 1),
                    "after_s": round(gap, 1),
                    "tool": call.tool,
                    "label": call.label,
                    "call_id": call.id,
                    "repeats_call_id": before[1].id,
                    "alike": round(alike, 3),
                }
            )
    return found


def _call_row(call: _Call, start: float, end: float) -> dict[str, Any]:
    until = call.ended if call.ended is not None else end
    waited = _merged(call.waits)
    return {
        "call_id": call.id,
        "tool": call.tool,
        "label": call.label,
        "at_s": round(call.opened - start, 1),
        "run_s": _seconds(_without([(call.began, until)], waited)),
        "waited_s": _seconds(waited),
        "argument_chars": call.chars,
        "argument_chars_at_least": call.at_least,
        "result_chars": call.result_chars,
        "state": "running" if call.ended is None else "failed" if call.failed else "completed",
        **({"parent_call_id": call.parent_id} if call.parent_id else {}),
    }


def _turn(
    message: Mapping[str, Any], asked_at: float | None, recorded: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """One assistant message as a timeline; ``None`` when it records no time."""
    created, updated = _epoch(message.get("created_at")), _epoch(message.get("updated_at"))
    if created is None or updated is None:
        return None
    start = min(created, asked_at) if asked_at is not None else created
    steps, nested = _steps(message)
    calls = [call for step in steps for call in step.calls]
    end = max([updated, start, *(call.ended or updated for call in calls)])
    steps = _join_model(steps, recorded, start, end)

    by_kind: dict[str, list[Interval]] = {"person": [], "agents": [], "tools": []}
    for call in [*calls, *nested]:
        by_kind["person"] += call.waits
        kind = "person" if call.tool in PERSON_TOOLS else "agents"
        by_kind[kind if kind == "person" or call.tool in AGENT_TOOLS else "tools"].append(
            (call.began, call.ended if call.ended is not None else end)
        )
    person = _merged(by_kind["person"])
    model = _without((step.model for step in steps if step.model), person)
    agents = _without(by_kind["agents"], [*person, *model])
    tools = _without(by_kind["tools"], [*person, *model, *agents])
    spent = {
        "model_s": _seconds(model),
        "tools_s": _seconds(tools),
        "person_s": _seconds(person),
        "agents_s": _seconds(agents),
    }
    elapsed = round(end - start, 1)
    typed = [(step, call) for step in steps for call in step.calls]
    repeated = _repeats(typed, start)
    largest = sorted((call for _, call in typed), key=lambda call: -call.chars)[:_LARGEST]
    return {
        "message_id": str(message.get("id") or ""),
        "turn_id": str(message.get("turn_id") or ""),
        "started_at": datetime.fromtimestamp(start, UTC).isoformat(),
        "state": str(
            (message.get("metadata") or {}).get("status") or message.get("stop_reason") or ""
        ),
        "summary": {
            "elapsed_s": elapsed,
            **spent,
            "other_s": round(max(0.0, elapsed - sum(spent.values())), 1),
            "model_time": "recorded"
            if steps and all(step.recorded for step in steps)
            else "between_steps",
            "steps": len(steps),
            "tool_calls": len(calls) + len(nested),
            "argument_chars": sum(call.chars for call in calls),
            "output_tokens": sum(s.tokens or 0 for s in steps) if recorded else None,
            "largest_arguments": [
                {"tool": c.tool, "label": c.label, "call_id": c.id, "chars": c.chars}
                for c in largest
                if c.chars >= REPEAT_MIN_CHARS
            ],
            "repeated_arguments": repeated,
            "called_again": _again(typed, start, {row["call_id"] for row in repeated}),
        },
        "steps": [
            {
                "at_s": round((step.model or (start, start))[0] - start, 1),
                "model_s": round((step.model or (0, 0))[1] - (step.model or (0, 0))[0], 1),
                "first_token_s": step.first_token_s,
                "output_chars": step.text_chars + sum(call.chars for call in step.calls),
                "output_tokens": step.tokens,
                "calls": [
                    _call_row(call, start, end)
                    for made in step.calls
                    for call in [made, *(row for row in nested if row.parent_id == made.id)]
                ],
            }
            for step in steps
        ],
    }


def build_timeline(
    messages: Iterable[Mapping[str, Any]], events: Iterable[Mapping[str, Any]] = ()
) -> dict[str, Any]:
    """Lay the turns of a conversation out as steps, with what each cost.

    Args:
        messages: The conversation's messages as its record or its message list holds
            them, in any order. A list that cut long arguments gives their first part and
            their size; ``compared_chars`` then says how much of a repeat was compared.
        events: The trace's ``lm.call`` events. Without them the model's time is the gap in
            front of each step, which counts CLIO's own work between steps as the model's;
            ``summary.model_time`` says which one it is.

    Returns:
        ``{"turns": [...]}``, oldest first: per turn a ``summary`` and its ``steps``.
    """
    ordered = sorted(messages, key=lambda message: str(message.get("created_at") or ""))
    recorded = _model_calls(events)
    turns: list[dict[str, Any]] = []
    asked: dict[str, float | None] = {}
    replies = [message for message in ordered if message.get("role") == "assistant"]
    for message in ordered:
        if message.get("role") == "user":
            asked[str(message.get("turn_id") or message.get("id"))] = _epoch(
                message.get("created_at")
            )
    for index, message in enumerate(replies):
        turn_id = str(message.get("turn_id") or "")
        same = [reply for reply in replies if str(reply.get("turn_id") or "") == turn_id]
        rows = [row for row in recorded if row["turn_id"] == turn_id]
        if len(same) > 1:  # a paused turn: each message takes the calls of its own time
            low = _epoch(message.get("created_at")) or 0.0
            following = [_epoch(r.get("created_at")) or 0.0 for r in replies[index + 1 :]]
            rows = [r for r in rows if low <= r["interval"][0] < min(following, default=1e18)]
        first = same[0] is message
        turn = _turn(message, asked.get(turn_id) if first else None, rows)
        if turn is not None:
            turns.append(turn)
    return {"turns": turns}


def _clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def _call_text(call: Mapping[str, Any]) -> str:
    inside = "  in the script: " if call.get("parent_call_id") else ""
    label = f" [{call['label']}]" if call["label"] else ""
    waited = f", waited {call['waited_s']:g}s for a person" if call["waited_s"] else ""
    state = "" if call["state"] == "completed" else f", {call['state']}"
    return (
        f"{inside}{call['tool']}{label}: {call['run_s']:g}s{waited}{state}, "
        f"{call['argument_chars']:,}{'+' if call['argument_chars_at_least'] else ''} in, {call['result_chars']:,} out"
    )


def _summary_lines(summary: Mapping[str, Any]) -> list[str]:
    how = "" if summary["model_time"] == "recorded" else " (the gaps between steps)"
    tokens = summary["output_tokens"]
    written = f", {tokens:,} tokens written" if tokens else ""
    lines = [
        f"  {summary['elapsed_s']:g}s in all: model {summary['model_s']:g}s{how}, "
        f"tools {summary['tools_s']:g}s, other agents {summary['agents_s']:g}s, "
        f"a person {summary['person_s']:g}s, the rest {summary['other_s']:g}s",
        f"  {summary['steps']} steps, {summary['tool_calls']} tool calls, "
        f"{summary['argument_chars']:,} characters of arguments{written}",
    ]
    if summary["largest_arguments"]:
        lines.append("  Largest arguments:")
        for row in summary["largest_arguments"]:
            label = f" [{row['label']}]" if row["label"] else ""
            lines.append(f"    {row['chars']:>8,}  {row['tool']}{label}")
    if summary["repeated_arguments"]:
        lines.append("  Written again:")
    for row in summary["repeated_arguments"]:
        part = row["compared_chars"]
        cut = f" (first {part:,} characters compared)" if part < row["chars"] else ""
        lines.append(
            f"    {_clock(row['at_s']):>6}  {row['tool']}: {int(row['share'] * 100)}% of its "
            f"{row['chars']:,} characters were in {row['repeats_tool']} at "
            f"{_clock(row['repeats_at_s'])}{cut}; that step took the model "
            f"{row['step_model_s']:g}s"
        )
    if summary["called_again"]:
        lines.append("  Called again at once:")
    for row in summary["called_again"]:
        same = (
            "the same input" if row["alike"] == 1 else f"an input {int(row['alike'] * 100)}% alike"
        )
        lines.append(
            f"    {_clock(row['at_s']):>6}  {row['tool']} with {same}, {row['after_s']:g}s later"
        )
    return lines


def render_timeline(timeline: Mapping[str, Any]) -> str:
    """The timeline of :func:`build_timeline` as plain text, one block per turn."""
    lines: list[str] = []
    for number, turn in enumerate(timeline["turns"], start=1):
        state = f" ({turn['state']})" if turn["state"] else ""
        lines += [f"Turn {number}, {turn['started_at']}{state}", *_summary_lines(turn["summary"])]
        lines.append("  At     Model    Wrote  Then")
        for step in turn["steps"]:
            lead = (
                f"  {_clock(step['at_s']):<6} {step['model_s']:>5.0f}s {step['output_chars']:>8,}"
            )
            texts = [_call_text(call) for call in step["calls"]] or ["(no tool call)"]
            lines.append(f"{lead}  {texts[0]}")
            lines += [" " * len(lead) + f"  {text}" for text in texts[1:]]
        lines.append("")
    for child in timeline.get("children") or []:
        lines.append(f"Subagent {child['session_id']} [{child['title']}]: {child['status']}")
    return "\n".join(lines).rstrip() or "No turn with recorded times."
