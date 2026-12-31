"""What a reader of the transcript sees for the builder's tools.

``session_record``: Read the record of <session> (or N sessions), each a session link
with its turns, tool calls, children and size, and the file it was written to.
``optimize_scope``: the window and the sessions in it, each linked with its evidence.
``optimize_report_shown``: whether the watermark moved and what was declined.
Refusals name their typed reason as a failure.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _row(result: Any, structured: Any) -> Mapping[str, Any]:
    for value in (structured, result):
        if isinstance(value, Mapping):
            return value
    return {}


def _failed(action: str, row: Mapping[str, Any], blocks: list[dict[str, Any]]) -> dict[str, Any]:
    reason = str(row.get("reason") or "failed")
    return {
        "action": action,
        "status": "failed",
        "summary": reason.replace("_", " ").capitalize(),
        "blocks": [
            *blocks,
            {
                "id": "refusal",
                "type": "text",
                "label": "Refused",
                "text": str(row.get("error") or reason),
                "severity": "error",
            },
        ],
    }


def _plural(n: int, word: str, plural: str = "") -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _session_link(sid: str, label: str, block_id: str) -> dict[str, Any]:
    return {"id": block_id, "type": "link", "target": "session", "uri": sid, "label": label or sid}


def session_record_start(args: Mapping[str, Any]) -> dict[str, Any]:
    wanted = [str(s) for s in args.get("sessions") or [] if str(s)]
    blocks = [_session_link(sid, sid, f"want-{i}") for i, sid in enumerate(wanted)]
    return {
        "action": "Read the record of",
        "subject": blocks[0]["id"] if len(blocks) == 1 else None,
        "status": "running",
        "summary": _plural(len(wanted), "session") if wanted else "this conversation",
        "blocks": blocks,
    }


def session_record(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
    row = _row(result, structured)
    wanted = [str(s) for s in args.get("sessions") or [] if str(s)]
    if not row.get("written"):
        refused = [str(s) for s in row.get("refused") or wanted]
        refused_blocks = [_session_link(sid, sid, f"refused-{i}") for i, sid in enumerate(refused)]
        return _failed("Read the record of", row, refused_blocks)
    records = [r for r in row.get("records") or [] if isinstance(r, Mapping)]
    blocks: list[dict[str, Any]] = []
    for i, record in enumerate(records):
        sid = str(record.get("session_id") or "")
        blocks.append(_session_link(sid, str(record.get("title") or sid), f"session-{i}"))
        top = ", ".join(f"{t.get('tool')} {t.get('calls')}" for t in record.get("top_tools") or [])
        facts = [
            _plural(int(record.get("turns") or 0), "turn"),
            _plural(int(record.get("tool_calls") or 0), "tool call"),
            _plural(int(record.get("children") or 0), "child session"),
            f"{int(record.get('size_bytes') or 0) / 1024:.0f} KB",
        ]
        text = ", ".join(facts) + (f"\nMost used: {top}" if top else "")
        rated = record.get("ratings") or {}
        if rated:
            words = {"good": "liked", "bad": "disliked", "comment": "commented on"}
            text += "\nThe person's ratings: " + ", ".join(
                f"{count} {words.get(kind, kind)}" for kind, count in sorted(rated.items())
            )
        issues = [str(x) for x in record.get("issues") or [] if x]
        if issues:
            text += "\nGaps in the record: " + ", ".join(sorted(set(issues)))
        blocks.append({"id": f"facts-{i}", "type": "text", "text": text})
        blocks.append(
            {
                "id": f"file-{i}",
                "type": "link",
                "target": "file",
                "uri": str(record.get("path") or ""),
                "label": f"{sid}.json",
            }
        )
    title = str(records[0].get("title") or "") if len(records) == 1 else ""
    return {
        "action": "Read the record of",
        "subject": "session-0" if len(records) == 1 else None,
        "summary": title or _plural(len(records), "session"),
        "blocks": blocks,
    }


def plugin_files(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
    """Read plugin <name>: how many files, their paths, and what is still to read or no text."""

    row = _row(result, structured)
    name = str(row.get("plugin") or args.get("plugin") or "")
    blocks: list[dict[str, Any]] = [{"id": "plugin", "type": "text", "text": name}]
    if not row.get("read"):
        return {**_failed("Read plugin", row, blocks), "subject": "plugin"}
    files = row.get("files") or {}
    lines = [f"{path} ({len(str(text)):,} characters)" for path, text in files.items()]
    if more := [f"{it['file']} from line {it['line']}" for it in row.get("more") or []]:
        lines.append("Still to read: " + ", ".join(more))
    skipped = [str(x) for x in row.get("not_text") or []]
    if skipped:
        lines.append("Not text, left out: " + ", ".join(skipped))
    blocks.append({"id": "files", "type": "text", "text": "\n".join(lines)})
    return {
        "action": "Read plugin",
        "subject": "plugin",
        "summary": _plural(len(files), "file"),
        "blocks": blocks,
    }


def try_plugin_page(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
    """Try <the page>: the picture, what the page told of itself, and what went wrong in it."""

    row = _row(result, structured)
    title = str(row.get("title") or args.get("plugin") or args.get("from_folder") or "")
    blocks: list[dict[str, Any]] = [{"id": "page", "type": "text", "text": title}]
    if not row.get("sha256"):
        wrong_there = _findings(row.get("findings"), "failed", "error")
        return {**_failed("Try page", row, [*blocks, *wrong_there]), "subject": "page"}
    if row.get("artifact_id"):
        blocks.append(
            {
                "id": "image",
                "type": "link",
                "target": "artifact",
                "uri": row["artifact_id"],
                "label": f"What {title} showed",
            }
        )
    if row.get("file"):
        blocks.append(
            {
                "id": "file",
                "type": "link",
                "target": "file",
                "uri": str(row["file"]),
                "label": str(row["file"]),
            }
        )
    wrong = [("errors", "Errors"), ("failed_requests", "Asked for and did not get")]
    for key, label in wrong:
        if rows := [str(line) for line in row.get(key) or []]:
            text = "\n".join(rows)
            blocks.append(
                {"id": key, "type": "code", "label": label, "text": text, "severity": "error"}
            )
    if state := [str(line) for line in row.get("state") or []]:
        blocks.append(
            {"id": "state", "type": "code", "label": "View state", "text": "\n".join(state)}
        )
    if asked := [str(line) for line in row.get("asked") or []]:
        blocks.append(
            {"id": "asked", "type": "text", "label": "Asked of CLIO", "text": "\n".join(asked)}
        )
    count = sum(len(row.get(key) or []) for key, _label in wrong)
    themes = row.get("themes") or []
    looks = "Light and dark" if len(themes) > 1 else f"{str(themes[0]).capitalize()} look"
    return {
        "action": "Try page",
        "subject": "page",
        "summary": f"{looks}, {_plural(count, 'problem')}" if count else f"{looks}, no errors",
        "blocks": blocks,
    }


def optimize_scope(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
    row = _row(result, structured)
    plugin = str(args.get("plugin") or "")
    action = (
        f"Find the sessions {plugin} ran in" if plugin else "Find the sessions to optimize from"
    )
    if not row.get("listed"):
        return _failed(action, row, [])
    sessions = [s for s in row.get("sessions") or [] if isinstance(s, Mapping)]
    window = {
        "named": "Sessions the person named",
        "since": f"Since {row.get('since')}",
        "days": f"Since {row.get('since')}",
        "plugin_window": f"Last 90 days, since {row.get('since')}",
        "watermark": f"Since the last /optimize, {row.get('since')}",
        "first_run": f"First run: the last 30 days, since {row.get('since')}",
    }.get(str(row.get("basis") or ""), "")
    blocks: list[dict[str, Any]] = [
        {"id": "window", "type": "text", "label": "Window", "text": window}
    ]
    for i, session in enumerate(sessions):
        sid = str(session.get("session_id") or "")
        blocks.append(_session_link(sid, str(session.get("title") or sid), f"session-{i}"))
        evidence = [str(e) for e in session.get("evidence") or []]
        detail = f"{session.get('updated_at', '')}, {_plural(int(session.get('message_count') or 0), 'message')}"
        if evidence:
            detail += "\n" + "; ".join(evidence)
        blocks.append({"id": f"session-{i}-detail", "type": "text", "text": detail})
    if row.get("left_out"):
        blocks.append(
            {
                "id": "left-out",
                "type": "text",
                "label": "Not listed",
                "text": f"{row['left_out']} older sessions are past the scope's limit.",
                "severity": "warning",
            }
        )
    declined = [d for d in row.get("declined") or [] if isinstance(d, Mapping)]
    if declined:
        blocks.append(
            {
                "id": "declined",
                "type": "text",
                "label": "Declined before",
                "text": "\n".join(str(d.get("summary") or d.get("key")) for d in declined),
            }
        )
    return {
        "action": action,
        "summary": _plural(len(sessions), "session") if sessions else "No sessions in scope",
        "blocks": blocks,
    }


def optimize_report_shown(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
    row = _row(result, structured)
    action = "Record the optimize report"
    if not row.get("recorded"):
        return _failed(action, row, [])
    blocks: list[dict[str, Any]] = []
    if row.get("watermark_moved"):
        blocks.append(
            {
                "id": "watermark",
                "type": "text",
                "label": "Next /optimize starts",
                "text": str(row.get("watermark") or ""),
            }
        )
    declined = [d for d in args.get("declined") or [] if isinstance(d, Mapping)]
    if declined:
        blocks.append(
            {
                "id": "declined",
                "type": "text",
                "label": "Declined",
                "text": "\n".join(str(d.get("summary") or d.get("key")) for d in declined),
            }
        )
    summary = "Watermark moved" if row.get("watermark_moved") else "Recorded"
    if declined:
        summary += f", {_plural(len(declined), 'finding')} declined"
    return {"action": action, "summary": summary, "blocks": blocks}


#: What became of the version, by ``PluginState``.
_PLUGIN_STATES = {
    "written": "Saved: you are asked once it has been tried",
    "accepted": "Accepted: in effect from the next message",
    "accepted_here": "In this conversation only, from the next message",
    "declined": "Declined: nothing of this version runs",
    "waiting": "Waiting for your answer: nothing of this version runs",
    "refused": "Not used",
}


#: Where an accepted one is used, by ``AppliesTo``.
_USED_IN = {
    "here": "in this conversation",
    "workspace": "in this project's conversations",
    "every_conversation": "in all your conversations",
}


def _findings(rows: Any, status: str, severity: str) -> list[dict[str, Any]]:
    """What the check of a plugin found: where, what is wrong, and the fix."""

    blocks: list[dict[str, Any]] = []
    for i, row in enumerate(rows or []):
        if not isinstance(row, Mapping):
            continue
        place = str(row.get("file") or "")
        if row.get("line"):
            place += f", line {row['line']}"
        text = " ".join(str(row[key]) for key in ("problem", "fix") if row.get(key))
        blocks.append(
            {
                "id": f"{status}-{i}",
                "type": "check",
                "label": place or "The plugin",
                "status": status,
                "text": text,
                "severity": severity,
            }
        )
    return blocks


#: The reason of changes that could not be made.
_NOT_APPLIED = "change_not_applied"


def make_plugin_presentation(
    args: Mapping[str, Any], result: Any, structured: Any
) -> dict[str, Any]:
    """Write plugin <name>: its version, what changed (a diff), its parts and its trust."""

    row = _row(result, structured)
    name = str(row.get("plugin") or args.get("name") or "")
    action = "Write plugin"
    blocks: list[dict[str, Any]] = [{"id": "plugin", "type": "text", "text": name}]
    if not row.get("installed") and row.get("reason") not in ("check_failed", _NOT_APPLIED):
        return {**_failed(action, row, blocks), "subject": "plugin"}
    version = int(row.get("version") or 0)
    if row.get("variation_of"):
        blocks.append(
            {
                "id": "variation",
                "type": "text",
                "label": "Variation of",
                "text": str(row["variation_of"]),
            }
        )
    changes = [
        *(f"Added {p}" for p in row.get("added") or []),
        *(f"Changed {p}" for p in row.get("changed") or []),
        *(f"Removed {p}" for p in row.get("removed") or []),
    ]
    if version > 1:
        blocks.append(
            {
                "id": "changes",
                "type": "text",
                "label": f"Version {version}",
                "text": "\n".join(changes) or "No file changed",
            }
        )
    if row.get("diff"):
        blocks.append({"id": "diff", "type": "diff", "text": str(row["diff"])})
    if row.get("reason") in ("check_failed", _NOT_APPLIED):
        blocks += _findings(row.get("findings"), "failed", "error")
        return {
            "action": action,
            "subject": "plugin",
            "status": "failed",
            "summary": f"{_plural(len(row.get('findings') or []), 'mistake')}, nothing saved"
            if row["reason"] == "check_failed"
            else "The changes do not fit the files",
            "blocks": blocks,
        }
    parts = [
        *(f"Flow {f}" for f in row.get("flows") or []),
        *(f"Tool {t}" for t in row.get("tools") or []),
        *(f"Hook {h}" for h in row.get("hooks") or []),
    ]
    if parts:
        blocks.append(
            {
                "id": "parts",
                "type": "text",
                "label": "Parts that run code",
                "text": "\n".join(parts),
            }
        )
    blocks += _findings(row.get("warnings"), "to_check", "warning")
    state = str(row.get("state") or "")
    trust = _PLUGIN_STATES.get(state, "")
    if state == "accepted" and (where := _USED_IN.get(str(row.get("applies_to")))):
        trust += f", {where}"
    if row.get("accepted_with_version"):
        trust += f"\nA fix under your yes to version {row['accepted_with_version']}: its card is the same"
    if opens := [str(kind) for kind in row.get("opens") or []]:
        trust += f"\nOpens {', '.join(opens)} files"
    if state == "waiting" and row.get("trusted"):
        trust = "Text only: added where it is offered and accepted"
    blocks.append({"id": "trust", "type": "text", "label": "In use", "text": trust or state})
    if row.get("comment"):
        blocks.append(
            {"id": "comment", "type": "text", "label": "You said", "text": str(row["comment"])}
        )
    if state == "refused":
        blocks.append(
            {
                "id": "refusal",
                "type": "text",
                "label": "Refused",
                "text": str(row.get("error") or row.get("reason") or ""),
                "severity": "error",
            }
        )
    if not version:  # nothing new was written: the person is asked about what is there
        action = "Ask about plugin" if args.get("ask") else "Look at plugin"
    return {
        "action": action,
        "subject": "plugin",
        "summary": f"Version {version}, check passed" if version else trust.partition("\n")[0],
        "blocks": blocks,
    }
