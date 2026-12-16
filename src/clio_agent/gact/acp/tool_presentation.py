"""Standard backend ToolPresentation projection for ACP Code tool and bridge calls."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path, PureWindowsPath
from typing import Any

from clio_agent.gact.tool_result_presentation import ToolPresentation
from clio_agent.tools.tool_presentation import _CODE_LANGUAGE_BY_NAME, _CODE_LANGUAGE_BY_SUFFIX

_BRIDGE = "mcp_clio-bridge_"
_INSPECTION_MAX_BYTES = 2_000_000
_OPEN = frozenset({"pending", "in_progress"})
_STATES = {
    "pending": "pending",
    "in_progress": "running",
    "completed": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
}
_DECISIONS = {
    "allow": "Allowed once",
    "allow_session": "Allowed for this thread",
    "allow_workspace": "Allowed for this workspace",
}
_INTERRUPTION = "The turn ended before this call reported a result."
_MCP_ENV = re.compile(r'^\{\s*"server"\s*:\s*"[^"]*"\s*,\s*"tool"\s*:\s*"[^"]*"\s*,\s*"result"\s*:')
_FENCED = re.compile(r"^(`{3,})[\w-]*\n([\s\S]*?)\n?\1\s*$")
_CONTENT_TAG = re.compile(r"<content>\n?([\s\S]*?)(?:\n</content>|$)")
_NUMBERED = re.compile(r"^(\d+)\t")
_CLOSE_QUOTE = re.compile(r'(?<!\\)(?:\\\\)*"')
_STEER_PREFIX = re.compile(r"^[a-z_]+:\s*")


def _rec(v: Any) -> Mapping[str, Any]:
    return v if isinstance(v, Mapping) else {}


def _str(v: Any) -> str:
    return v if isinstance(v, str) else ""


def _list(v: Any) -> list[Any]:
    return v if isinstance(v, list) else []


def _blk(bid: str, btype: str, **kw: Any) -> dict[str, Any]:
    return {"id": bid, "type": btype, **{k: v for k, v in kw.items() if v is not None}}


def _lines(s: str) -> list[str]:
    return s[:-1].split("\n") if s.endswith("\n") else (s.split("\n") if s else [])


def _unfenced(s: str) -> str:
    return m.group(2) if (m := _FENCED.match(s)) else s


def _common_prefix(a: list[str], b: list[str]) -> int:
    n = 0
    while n < len(a) and n < len(b) and a[n] == b[n]:
        n += 1
    return n


def _language(path: str) -> str:
    p = PureWindowsPath(path)
    return _CODE_LANGUAGE_BY_NAME.get(p.name.lower()) or _CODE_LANGUAGE_BY_SUFFIX.get(
        p.suffix.lower(), ""
    )


def _file_link(path: str) -> dict[str, Any]:
    parts = [p for p in re.split(r"[\\/]", path) if p]
    return _blk("file-link", "link", target="file", uri=path, label=parts[-1] if parts else path)


def working_folder(cwd: str, root: str) -> str:
    """Display ``cwd`` relative to ``root`` when inside the worktree."""
    base = root.rstrip("\\/")
    if not base or not cwd.startswith(base):
        return cwd
    rest = cwd[len(base) :]
    return "" if rest == "" else (rest[1:] if rest[0] in ("/", "\\") else cwd)


def edited_path(state: Mapping[str, Any]) -> str:
    inp, diffs, locs = (
        _rec(state.get("raw_input")),
        state.get("diffs") or (),
        state.get("locations") or (),
    )
    return (
        _str(inp.get("path"))
        or _str(inp.get("file_path"))
        or (_str(diffs[0].get("path")) if diffs else "")
        or (_str(locs[0]) if locs else "")
    )


def _replacement(state: Mapping[str, Any]) -> tuple[str, str] | None:
    diffs = _list(state.get("diffs"))
    if len(diffs) == 1:
        return _str(diffs[0].get("oldText")), _str(diffs[0].get("newText"))
    if diffs:
        return None
    inp = _rec(state.get("raw_input"))
    if isinstance(inp.get("old_string"), str) or isinstance(inp.get("new_string"), str):
        return _str(inp.get("old_string")), _str(inp.get("new_string"))
    return ("", inp["content"]) if isinstance(inp.get("content"), str) else None


def replacement_diff(old_text: str, new_text: str, start_line: int = 1) -> str:
    """Build one unified diff hunk from an edit tool's before/after strings."""
    before, after = _lines(old_text), _lines(new_text)
    head, tail = _common_prefix(before, after), 0
    while (
        tail < len(before) - head
        and tail < len(after) - head
        and before[-1 - tail] == after[-1 - tail]
    ):
        tail += 1
    end_b, end_a = len(before) - tail, len(after) - tail
    hdr = f"@@ -{start_line if before else 0},{len(before)} +{start_line if after else 0},{len(after)} @@"
    return "\n".join(
        [
            hdr,
            *(f" {ln}" for ln in before[:head]),
            *(f"-{ln}" for ln in before[head:end_b]),
            *(f"+{ln}" for ln in after[head:end_a]),
            *(f" {ln}" for ln in before[end_b:]),
        ]
    )


def _locate_edit_start_line(state: Mapping[str, Any], worktree: str) -> int | None:
    edit, rel = _replacement(state), edited_path(state)
    if not edit or not rel or not worktree:
        return None
    after = _lines(edit[1])
    head = _common_prefix(_lines(edit[0]), after)
    added = after[head:]
    if not added:
        return None
    target = Path(rel) if Path(rel).is_absolute() else Path(worktree) / rel
    try:
        if not target.is_file() or target.stat().st_size > _INSPECTION_MAX_BYTES:
            return None
        file_lines = _lines(target.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    fallback, span = None, len(added)
    for idx in range(len(file_lines) - span + 1):
        if file_lines[idx : idx + span] != added:
            continue
        start = max(1, idx + 1 - head)
        if head and idx >= head and file_lines[idx - head : idx] == after[:head]:
            return start
        fallback = start if fallback is None else fallback
    return fallback


def _read_body(text: str, path: str) -> dict[str, Any]:
    inner = m.group(1) if (m := _CONTENT_TAG.search(text)) else _unfenced(text)
    lines = inner.split("\n")
    first = _NUMBERED.match(lines[0]) if lines else None
    numbered = first is not None and all((not ln) or _NUMBERED.match(ln) for ln in lines)
    body = "\n".join(_NUMBERED.sub("", ln, count=1) for ln in lines) if numbered else inner
    return _blk(
        "file",
        "code",
        text=body,
        start_line=int(first.group(1)) if numbered and first else None,
        language=_language(path) or None if path else None,
    )


def _mcp_result_text(text: str) -> str:
    try:
        content = _rec(_rec(json.loads(text)).get("result")).get("content")
        return "\n".join(t for e in _list(content) if (t := _str(_rec(e).get("text"))))
    except ValueError:
        if not (m := re.search(r'"text"\s*:\s*"', text)):
            return ""
        rest = text[m.end() :]
        esc = rest[: c.end() - 1] if (c := _CLOSE_QUOTE.search(rest)) else rest
        for cut in range(6):
            try:
                decoded = json.loads(f'"{esc[: len(esc) - cut] if cut else esc}"')
                return decoded if isinstance(decoded, str) else ""
            except ValueError:
                continue
        return ""


def _parse_failure(state: Mapping[str, Any]) -> tuple[str, bool]:
    text = _str(state.get("text"))
    if state.get("status") != "failed" or not text:
        return "", False
    if _MCP_ENV.match(text):
        return _mcp_result_text(text) or text, False
    plain = _unfenced(text)
    try:
        err = _rec(_rec(json.loads(plain)).get("error"))
        denied = err.get("type") == "tool_permission_denied" and err.get("reason") == "user_denied"
        return _str(err.get("message")) or plain, denied
    except ValueError:
        return plain, False


def _span(v: str) -> str:
    return f"`{v.replace('`', chr(39))}`"


def _context_md(r: Mapping[str, Any]) -> str:
    repo, brief = _rec(r.get("repository")), _rec(r.get("handoff"))
    files = [_span(s) for f in _list(brief.get("files")) if (s := _str(f))]
    constraints = [s for c in _list(brief.get("constraints")) if (s := _str(c))]
    rows = [
        f"- **Repository** {_span(v)}" if (v := _str(repo.get("repo_root"))) else "",
        f"- **Branch** {_span(v)}" if (v := _str(repo.get("branch"))) else "",
        f"- **Workspace** {v}" if (v := _str(_rec(r.get("workspace")).get("name"))) else "",
        f"- **Goal** {v}" if (v := _str(brief.get("objective"))) else "",
        f"- **Files** {', '.join(files)}" if files else "",
        f"- **Constraints** {'; '.join(constraints)}" if constraints else "",
        "- No conversation handed this thread a brief." if not r.get("handoff") else "",
    ]
    return "\n".join(row for row in rows if row)


def _transcript_md(r: Mapping[str, Any]) -> str:
    msgs = [_rec(m) for m in _list(r.get("messages"))]
    head = f"{len(msgs)} message{'s' if len(msgs) != 1 else ''} from the conversation that handed this over"
    title = _str(r.get("title"))
    lines = [
        f"- **{'You' if _str(m.get('role')) == 'user' else 'CLIO'}** "
        f"{(t[:400] + '…' if len(t) > 400 else t)}"
        for m in msgs
        for t in (re.sub(r"\s+", " ", _str(m.get("text"))).strip(),)
    ]
    return "\n".join([f"{head}: **{title}**" if title else head, "", *lines])


def _memory_md(r: Mapping[str, Any]) -> str:
    hits = [_rec(h) for h in _list(r.get("hits"))]
    if not hits:
        return "Nothing in memory matched."
    return "\n".join(
        f"- **{_str(h.get('name'))}** ({_str(h.get('category'))})"
        f"{': ' + d if (d := _str(h.get('description'))) else ''}"
        for h in hits
    )


_BRIDGE_VIEWS = {
    "clio_workspace_context": ("Read the thread's brief from CLIO", _context_md),
    "clio_session_transcript": ("Read the conversation that handed this over", _transcript_md),
    "clio_memory_search": ("Search CLIO memory", _memory_md),
}
_BRIDGE_UNAVAILABLE = {
    "no_source_conversation": "No conversation handed this thread over.",
    "memory_disabled": "Memory is turned off.",
    "bridge_token_unknown": "The thread's link to CLIO had already closed.",
}


def present_bridge_call(
    name: str, raw_input: Mapping[str, Any], result: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """Present one CLIO bridge MCP tool call from its served result."""
    if not name.startswith(_BRIDGE):
        return None
    tool = name[len(_BRIDGE) :]
    if tool == "ask_user_question":
        answers = [_rec(a) for a in _list(result.get("answers") if result else None)]
        questions = [_rec(q) for q in _list(raw_input.get("questions"))]
        blocks = [
            _blk(
                f"question-{i}",
                "text",
                label=_str(q.get("question")),
                text=(_str(answers[i].get("answer")) if i < len(answers) else "")
                or "\n".join(_str(_rec(o).get("label")) for o in _list(q.get("options"))),
            )
            for i, q in enumerate(questions)
        ]
        return {
            "action": "Ask a question"
            if len(questions) == 1
            else f"Ask {len(questions)} questions",
            "blocks": blocks,
        }
    if not result or tool not in _BRIDGE_VIEWS:
        return None
    action, fmt = _BRIDGE_VIEWS[tool]
    query = _str(raw_input.get("query")) if tool == "clio_memory_search" else ""
    reason = _str(result.get("reason"))
    body = (
        _BRIDGE_UNAVAILABLE.get(reason, f"CLIO could not answer ({reason}).")
        if result.get("available") is False
        else fmt(result)
    )
    blocks = [
        *([_blk("query", "text", text=query)] if query else []),
        _blk("result", "markdown", text=body),
    ]
    return {"action": action, "subject": "query" if query else None, "blocks": blocks}


def _file_view(
    action: str, path: str, body: dict[str, Any] | None, err: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "action": action,
        "subject": "file-link" if path else None,
        "blocks": [*([_file_link(path)] if path else []), *([body] if body else []), *err],
    }


def _present_state(state: Mapping[str, Any], failed: str, worktree: str) -> dict[str, Any]:
    inp, text = _rec(state.get("raw_input")), _str(state.get("text"))
    name, title, kind = _str(state.get("name")), _str(state.get("title")), _str(state.get("kind"))
    err = [_blk("error", "text", severity="error", text=failed)] if failed else []
    clio_res = _rec(state.get("clio_result")) or None
    if not err and (bridge := present_bridge_call(name, inp, clio_res)):
        return {**bridge, "output": text, "whole": True}
    served = _rec(clio_res.get("presentation")) if clio_res else {}
    if not err and isinstance(served.get("blocks"), list) and served["blocks"]:
        return {
            "action": _str(served.get("action")) or title or name,
            "subject": _str(served.get("subject")) or None,
            "blocks": list(served["blocks"]),
            "output": text,
            "whole": True,
        }
    cmd_res = _rec(state.get("command_result"))
    if kind == "execute" or cmd_res:
        raw_exit = cmd_res.get("exit_code")
        exit_code = (
            raw_exit if isinstance(raw_exit, int) and not isinstance(raw_exit, bool) else None
        )
        desc, cmd = (
            _str(inp.get("description")).strip(),
            _str(cmd_res.get("command")) or _str(inp.get("command")),
        )
        line = cmd.strip().split("\n", 1)[0][:160]
        subj = (
            _blk("description", "text", text=desc)
            if desc
            else (_blk("command", "text", text=cmd, label=line) if line else None)
        )
        term = _blk(
            "terminal",
            "terminal",
            command=cmd or title,
            path=working_folder(_str(cmd_res.get("cwd")), worktree),
            text="" if (failed or text.strip() == desc) else _unfenced(text),
            exit_code=exit_code,
            timed_out=bool(cmd_res.get("timed_out")),
        )
        return {
            "action": "Run",
            "subject": subj["id"] if subj else None,
            "failed": bool(cmd_res.get("timed_out")) or (exit_code is not None and exit_code != 0),
            "blocks": [*([subj] if subj else []), term],
        }
    if kind == "edit":
        path, edit = edited_path(state), _replacement(state)
        raw_line = state.get("file_line")
        fline = raw_line if isinstance(raw_line, int) else 1
        diff = (
            replacement_diff(edit[0], edit[1], fline)
            if edit
            else "\n".join(
                replacement_diff(_str(d.get("oldText")), _str(d.get("newText")))
                for d in (state.get("diffs") or ())
            )
        )
        return _file_view(
            "Write" if name == "write_file" else "Edit",
            path,
            _blk("diff", "diff", text=diff, path=path) if diff else None,
            err,
        )
    if kind == "read":
        locs = state.get("locations") or ()
        path = _str(inp.get("path")) or (_str(locs[0]) if locs else "")
        return _file_view("Read", path, _read_body(text, path) if (not err and text) else None, err)
    if kind == "search" and ("pattern" in inp or "glob" in inp):
        matches = err if err else ([_blk("matches", "code", text=_unfenced(text))] if text else [])
        return {
            "action": "Find files" if name == "glob_files" else "Search text",
            "subject": "query",
            "blocks": [
                _blk("query", "text", text=_str(inp.get("pattern")) or _str(inp.get("glob"))),
                *matches,
            ],
        }
    if not err and _MCP_ENV.match(text) and (mcp_text := _mcp_result_text(text)):
        return {
            "action": title or name,
            "output": text,
            "blocks": [
                _blk(
                    "output", "code" if re.match(r"^\s*[\[{]", mcp_text) else "text", text=mcp_text
                )
            ],
        }
    out: dict[str, Any] = {
        "action": title or name,
        "blocks": err if err else ([_blk("output", "text", text=text)] if text else []),
    }
    if err and _MCP_ENV.match(text):
        out["output"] = text
    return out


def merge_tool_state(
    before: Mapping[str, Any] | None, frame: Mapping[str, Any], *, now: str = ""
) -> dict[str, Any]:
    """Fold one raw ACP ``tool_call*`` frame onto ``before``."""
    prev = dict(before) if before else {}
    raw_content = frame.get("content")
    content = [_rec(e) for e in raw_content] if isinstance(raw_content, list) else None
    has_status = bool(_str(frame.get("status")))
    status = _str(frame.get("status")) or _str(prev.get("status")) or "pending"
    meta_root = _rec(frame.get("_meta"))
    fx_meta = meta_root.get("fx")
    tc_meta = _rec(_rec(fx_meta).get("toolCall"))
    mcp = _rec(tc_meta.get("mcp"))
    mcp_name = f"{_str(mcp.get('server'))}.{_str(mcp.get('tool'))}" if mcp.get("server") else ""
    text = (
        "\n".join(t for e in content if (t := _str(_rec(e.get("content")).get("text"))))
        if content is not None
        else None
    )
    diffs = (
        [
            {
                "path": _str(e.get("path")),
                "oldText": _str(e.get("oldText")),
                "newText": _str(e.get("newText")),
            }
            for e in content
            if e.get("type") == "diff"
        ]
        if content is not None
        else None
    )
    return {
        **prev,
        "tool_call_id": _str(frame.get("toolCallId")) or _str(prev.get("tool_call_id")),
        "name": _str(frame.get("name"))
        or mcp_name
        or _str(prev.get("name"))
        or _str(frame.get("kind"))
        or "tool",
        "title": _str(frame.get("title")) or _str(prev.get("title")),
        "kind": _str(frame.get("kind")) or _str(prev.get("kind")) or "other",
        "status": status,
        "raw_input": _rec(frame.get("rawInput"))
        if "rawInput" in frame
        else _rec(prev.get("raw_input")),
        "text": _str(prev.get("text"))
        if text is None
        else (text if has_status else _str(prev.get("text")) + text),
        "diffs": diffs
        if (diffs is not None and (diffs or has_status))
        else list(prev.get("diffs") or ()),
        "command_result": _rec(frame.get("command_result"))
        if frame.get("command_result")
        else prev.get("command_result"),
        "clio_result": _rec(frame.get("clio_result"))
        if frame.get("clio_result")
        else prev.get("clio_result"),
        "locations": [p for e in frame["locations"] if (p := _str(_rec(e).get("path")))]
        if isinstance(frame.get("locations"), list)
        else list(prev.get("locations") or ()),
        "internal": tc_meta.get("internal") is True or bool(prev.get("internal")),
        "fx": fx_meta is not None or bool(prev.get("fx")),
        "rejected": _rec(meta_root.get("claudeCode")).get("nonExecutionKind") == "user-rejected"
        or bool(prev.get("rejected")),
        "started_at": _str(prev.get("started_at")) or now,
        "completed_at": None
        if status in _OPEN
        else (_str(prev.get("completed_at")) or now or None),
    }


def build_tool_invocation(
    state: Mapping[str, Any], *, session_id: str, worktree: str = ""
) -> dict[str, Any]:
    """Project one merged ACP tool state into a standard v3 ``ToolInvocation`` dict."""
    cur = dict(state)
    if (cur.get("ended") == "cancelled" or cur.get("rejected")) and cur.get("status") == "failed":
        cur["text"] = ""
    fail_text, fail_denied = _parse_failure(cur)
    view = _present_state(cur, fail_text, worktree)
    action = _str(cur.get("approval_action"))
    denied = bool(cur.get("denied")) or action == "deny" or fail_denied
    ended, status = cur.get("ended"), _str(cur.get("status")) or "pending"
    inv_state = (
        "denied"
        if denied
        else (
            "cancelled"
            if ended == "cancelled"
            else ("failed" if ended == "interrupted" else _STATES.get(status, "pending"))
        )
    )
    settled, shown = status not in _OPEN, len(_str(cur.get("text")).encode("utf-8"))
    cmd = _rec(cur.get("command_result"))
    total_bytes = (
        int(cmd.get("stdout_bytes") or 0) + int(cmd.get("stderr_bytes") or 0) if cmd else 0
    )
    summary = ""
    if settled and not view.get("whole"):
        if cmd and total_bytes > shown:
            summary = f"{shown} of {total_bytes} bytes shown"
        elif not cmd and cur.get("fx") and status == "completed" and shown >= 197:
            summary = f"{shown} byte{'s' if shown != 1 else ''} shown"
    decision = "" if inv_state in ("denied", "cancelled") else _DECISIONS.get(action, "")
    blocks = list(view["blocks"])
    if ended == "interrupted":
        blocks.append(_blk("interrupted", "text", severity="warning", text=_INTERRUPTION))
    if decision:
        blocks.append(_blk("permission-decision", "text", label="Decision", text=decision))
    pres_raw: dict[str, Any] = {
        "action": view.get("action"),
        "subject": view.get("subject"),
        "summary": summary,
        "blocks": blocks,
    }
    if ended == "interrupted":
        pres_raw.update(status="interrupted", diagnostic=_INTERRUPTION)
    elif view.get("failed") and settled:
        pres_raw["status"] = "failed"
    presentation = ToolPresentation.model_validate(pres_raw).model_dump(
        exclude_none=True, exclude_unset=True
    )
    raw_input = dict(_rec(cur.get("raw_input")))
    if cwd := _str(cmd.get("cwd")):
        raw_input["cwd"] = cwd
    out: dict[str, Any] = {
        "id": _str(cur.get("tool_call_id")),
        "session_id": session_id,
        "name": _str(cur.get("name")) or "tool",
        "state": inv_state,
        "input": raw_input,
        "started_at": _str(cur.get("started_at")),
        "presentation": presentation,
    }
    if "output" in view:
        out["output"] = view["output"]
    if fail_text:
        out["error"] = fail_text
    if cur.get("completed_at"):
        out["completed_at"] = cur["completed_at"]
    if isinstance(dur := cmd.get("duration_ms"), (int, float)) and not isinstance(dur, bool):
        out["duration_ms"] = dur
    return out


def project_tool_frame(
    states: dict[str, dict[str, Any]],
    frame: Mapping[str, Any],
    *,
    session_id: str,
    worktree: str = "",
    now: str = "",
) -> dict[str, Any]:
    """Return a copy of ``frame`` enriched with standard ``tool`` (or ``internal: True``)."""
    row = dict(frame)
    if not (cid := _str(row.get("toolCallId"))):
        return row
    merged = merge_tool_state(states.get(cid), row, now=now)
    if (
        merged["kind"] == "edit"
        and merged["status"] == "completed"
        and merged.get("file_line") is None
    ):
        if (line := _locate_edit_start_line(merged, worktree)) is not None:
            merged["file_line"] = line
    states[cid] = merged
    if merged["internal"]:
        row["internal"] = True
        return row
    row["tool"] = build_tool_invocation(merged, session_id=session_id, worktree=worktree)
    return row


def apply_permission_resolution(
    states: dict[str, dict[str, Any]],
    payload: Mapping[str, Any],
    *,
    session_id: str = "",
    worktree: str = "",
) -> dict[str, Any] | None:
    """Record a resolved permission action on its tracked ACP tool call state."""
    cid, action = _str(payload.get("tool_call_id")), _str(payload.get("action"))
    if not (cid and action and cid in states):
        return None
    updated = {
        **states[cid],
        "approval_action": action,
        **({"denied": True} if action == "deny" else {}),
    }
    states[cid] = updated
    if updated.get("internal") or not session_id:
        return None
    return build_tool_invocation(updated, session_id=session_id, worktree=worktree)


def close_open_tools(
    states: dict[str, dict[str, Any]],
    *,
    session_id: str,
    worktree: str = "",
    cancelled: bool,
    now: str = "",
) -> list[dict[str, Any]]:
    """Build closing ``code.tool.update`` frames for open or user-rejected calls at turn end."""
    frames: list[dict[str, Any]] = []
    for cid, cur in list(states.items()):
        if cur.get("ended") or cur.get("denied"):
            continue
        if cur.get("rejected") and cur.get("status") == "failed":
            updated = {**cur, "ended": "cancelled"} if cancelled else {**cur, "denied": True}
            raw: dict[str, Any] = {
                "toolCallId": cid,
                "status": "cancelled" if cancelled else "failed",
            }
        elif cur.get("status") in _OPEN:
            updated = {
                **cur,
                "ended": "cancelled" if cancelled else "interrupted",
                "completed_at": now or cur.get("completed_at"),
            }
            raw = {
                "toolCallId": cid,
                "status": "cancelled" if cancelled else "failed",
                **({"reason": "turn_cancelled"} if cancelled else {}),
            }
        else:
            continue
        states[cid] = updated
        if not updated.get("internal"):
            raw["tool"] = build_tool_invocation(updated, session_id=session_id, worktree=worktree)
            frames.append(raw)
    return frames


def notice_for_event(event_type: str, payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project user-facing notice copy for ACP engine, transient model, and steer events."""
    detail = _str(payload.get("detail")) or _str(payload.get("reason"))
    if event_type == "code.engine.model" and payload.get("reason"):
        return {
            "severity": "warning",
            "text": f"The engine did not take the thread's model: {detail}",
        }
    if event_type == "code.engine.option" and payload.get("reason"):
        return {"severity": "warning", "text": f"The engine did not take a setting: {detail}"}
    if event_type == "code.model.failed" and payload.get("transient"):
        msg = (_str(payload.get("message")) or _str(payload.get("reason"))).rstrip(" \t\r\n:.")
        return {"severity": "warning", "text": f"The model call failed: {msg}"}
    if event_type == "code.worker.resume_failed":
        code = _str(payload.get("reason")).strip() or "resume_failed"
        extra = _str(payload.get("detail")).strip()
        if code in ("acp_session_not_listed", "acp_session_not_found"):
            text = f"The engine no longer has the saved conversation ({code}), so this turn started a fresh session."
        elif code == "engine_cannot_reopen":
            text = f"This engine cannot reopen saved conversations ({code}), so this turn started a fresh session."
        else:
            text = f"Could not reopen the saved engine conversation ({code}){': ' + extra if extra else '.'}"
        return {"severity": "warning", "text": text, "reason": code}
    if event_type == "code.worker.started" and payload.get("engine_switched_from"):
        return {
            "severity": "info",
            "text": "The chosen model runs on another engine, so this turn starts a fresh engine session.",
        }
    if event_type != "code.steer.settled":
        return None
    raw = _str(payload.get("text")).strip()
    steer = f"“{raw[:79]}…”" if len(raw) > 80 else f"“{raw}”"
    if payload.get("resent_as_prompt"):
        return {
            "severity": "info",
            "text": f"Your steer {steer} came after the turn ended, so it runs next.",
        }
    if payload.get("outcome") == "withdrawn":
        return {
            "severity": "info",
            "text": f"Your steer {steer} was withdrawn with the stopped turn.",
        }
    if payload.get("outcome") == "untracked_turn":
        return {
            "severity": "info",
            "text": f"The engine took your steer {steer} as a turn of its own.",
        }
    clean = _STEER_PREFIX.sub("", detail)
    return {
        "severity": "warning",
        "text": f"Your steer {steer} was not delivered{': ' + clean if clean else '.'}",
    }


def with_notice(event_type: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Attach projected ``notice`` metadata onto notice-bearing ACP events."""
    data = dict(payload)
    if "notice" not in data and (notice := notice_for_event(event_type, data)) is not None:
        data["notice"] = notice
    return data
