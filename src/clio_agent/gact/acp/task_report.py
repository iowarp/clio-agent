"""Handoff brief, child first prompt and settled report for an ACP coding child."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from clio_agent.gact.acp import fx_adapter
from clio_agent.gact.code_git import CodeGitError, worktree_diff
from clio_agent.gact.code_git.worktrees import _run_git
from clio_agent.gact.workspaces import DEFAULT_WORKSPACE_ID

logger = logging.getLogger(__name__)
_OUTPUT_CHARS = 600
_MAX_COMMANDS = 12
_MAX_FILES = 60
_MAX_COMMITS = 20
_DIFF_BYTES = 24_000
_CHECKOUT_FILES_SHOWN = 8
_REQUEST_CHARS = 400
_COMMAND_CHARS = 120
TASK_ORIGIN = "task"
_STATUS_WORDS = {"M": "modified", "A": "added", "??": "new", "D": "deleted", "R": "renamed"}


def message_text(msg: Any) -> str:
    return "".join(
        str(getattr(p, "text", "") or "")
        for p in getattr(msg, "parts", None) or []
        if getattr(p, "type", "") == "text"
    )


def last_reply(app: Any, session_id: str, *, after: str = "") -> str:
    messages = getattr(app.state, "messages", None)
    rows = list(messages.get(session_id, [])) if messages is not None else []
    if after:
        ids = [getattr(m, "id", "") for m in rows]
        rows = rows[ids.index(after) + 1 :] if after in ids else []
    return next(
        (message_text(m) for m in reversed(rows) if getattr(m, "role", "") == "assistant"), ""
    )


def session_link(session: Any, fallback_title: str = "Code thread") -> str:
    title = str(getattr(session, "title", "") or "").strip() or fallback_title
    wid = str(getattr(session, "workspace_id", "") or DEFAULT_WORKSPACE_ID)
    return f"[{title.replace(']', ')')}](session://{wid}/{session.id})"


def thread_requests(app: Any, session_id: str) -> list[str]:
    """What the person said to a Code thread after its latest task, oldest first, clipped."""
    messages = getattr(app.state, "messages", None)
    out: list[str] = []
    for m in list(messages.get(session_id, [])) if messages is not None else []:
        meta = getattr(m, "metadata", None) or {}
        said = [message_text(m)] if getattr(m, "role", "") == "user" else []
        if said and meta.get("origin") == TASK_ORIGIN:
            out, said = [], []
        said += [
            str(f["payload"].get("text") or "")
            for f in meta.get("code_timeline") or []
            if isinstance(f, Mapping)
            and f.get("type") == "code.turn.steered"
            and isinstance(f.get("payload"), Mapping)
            and f["payload"].get("delivery") == "absorbed"
        ]
        for text in filter(None, (" ".join(raw.split()) for raw in said)):
            out.append(text if len(text) <= _REQUEST_CHARS else text[: _REQUEST_CHARS - 3] + "...")
    return out


def thread_tool_calls(app: Any, session_id: str) -> list[dict[str, Any]]:
    messages = getattr(app.state, "messages", None)
    return [
        dict(f["payload"])
        for m in (list(messages.get(session_id, [])) if messages is not None else [])
        for f in (getattr(m, "metadata", None) or {}).get("code_timeline") or []
        if isinstance(f, Mapping)
        and f.get("type") == "code.tool.update"
        and isinstance(f.get("payload"), Mapping)
    ]


def checkout_note(repo: str, changed: Sequence[str]) -> str:
    shown = ", ".join(changed[:_CHECKOUT_FILES_SHOWN])
    if (more := len(changed) - _CHECKOUT_FILES_SHOWN) > 0:
        shown += f" and {more} more"
    return f"Uncommitted changes in the checkout at {repo} ({shown}) are not in this worktree, which starts from the last commit"


def child_prompt(
    task: str,
    brief: Mapping[str, Any],
    git: Mapping[str, Any],
    checkout_changes: Sequence[str] = (),
) -> str:
    """The delegated task plus what the delegating conversation stated with it."""
    acceptance, context = brief.get("acceptance") or [], brief.get("context") or []
    files, constraints = brief.get("files") or [], brief.get("constraints") or []
    if not (acceptance or context or files or constraints or checkout_changes):
        return task.strip()
    lines = [task.strip(), "", "From the CLIO conversation that delegated this work:"]
    if repo := str(git.get("repo_root") or ""):
        lines.append(
            f"- Repository {repo}, branch {git.get('branch') or '?'}, working in {git.get('worktree_path') or repo}"
        )
        if checkout_changes:
            lines.append(f"- {checkout_note(repo, checkout_changes)}")
    elif folder := str(git.get("worktree_path") or ""):
        lines.append(f"- Working in {folder}, a folder no git repository holds; edits apply there")
    if files:
        lines.append("- Files named by the delegating agent: " + ", ".join(files))
    lines.extend(f"- Constraint: {c}" for c in constraints)
    lines.extend(f"- Context: {c}" for c in context)
    lines.extend(f"- Acceptance check, run it as written: `{c}`" for c in acceptance)
    lines.append("When done, say what you changed and which commands checked it.")
    return "\n".join(lines)


def commands_run(tool_calls: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every command the child ran, with its exit code and the end of its output, in order."""

    def ctext(call: Mapping[str, Any]) -> str:
        return "".join(
            inner["text"]
            for item in call.get("content") or []
            if isinstance(item, Mapping)
            and isinstance(inner := item.get("content"), Mapping)
            and isinstance(inner.get("text"), str)
        )

    merged: dict[str, dict[str, Any]] = {}
    for row in tool_calls:
        call = merged.setdefault(
            str(row.get("toolCallId") or len(merged)), {"_streamed": "", "_shown": ""}
        )
        if row.get("status") in ("in_progress", None):
            call["_streamed"] += ctext(row)
        elif "content" in row:
            call["_shown"] = ctext(row)
        call.update({k: v for k, v in row.items() if v is not None})
    out: list[dict[str, Any]] = []
    for call in merged.values():
        res = call["command_result"] if isinstance(call.get("command_result"), Mapping) else {}
        raw = call["rawInput"] if isinstance(call.get("rawInput"), Mapping) else {}
        cmd = res.get("command") or raw.get("command")
        if call.get("kind") != "execute" and not cmd:
            continue
        shown, streamed = call["_shown"], call["_streamed"]
        output = (
            streamed
            if streamed and (not shown or shown.rstrip().endswith(fx_adapter.CUT_MARKER))
            else shown
        )[-_OUTPUT_CHARS:]
        row = {
            "command": str(cmd or call.get("title") or ""),
            "status": str(call.get("status") or ""),
            "exit_code": res.get("exit_code"),
            "output": output,
        }
        if res.get("command") and not raw.get("command"):
            if (
                started := next(
                    (
                        r
                        for r in reversed(out)
                        if r["command"] == row["command"] and r["exit_code"] is None
                    ),
                    None,
                )
            ) is not None:
                if row["output"].rstrip().endswith(fx_adapter.CUT_MARKER) and started["output"]:
                    row["output"] = started["output"]
                started.update(row)
                continue
        out.append(row)
    return out[-_MAX_COMMANDS:]


def code_report(
    code_meta: Mapping[str, Any], tool_calls: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """The settled child's workspace facts: changed files, patch, commits and commands (blocking)."""
    wt_raw = str(code_meta.get("worktree_path") or code_meta.get("repo_root") or "").strip()
    base = str(code_meta.get("base_commit") or "").strip() or None
    report: dict[str, Any] = {
        "repo_root": str(code_meta.get("repo_root") or ""),
        "worktree_path": wt_raw,
        "branch": str(code_meta.get("branch") or ""),
        "base_branch": str(code_meta.get("base_branch") or ""),
        "base_commit": base or "",
        "commands": commands_run(tool_calls),
    }
    if not wt_raw or not Path(wt_raw).is_dir():
        return {**report, "changes_unavailable": "no_worktree"}
    try:
        diff = worktree_diff(Path(wt_raw), base_commit=base, max_bytes=_DIFF_BYTES)
    except CodeGitError as exc:
        logger.warning("acp_report_diff_failed worktree=%s reason=%s", wt_raw, exc.reason)
        return {**report, "changes_unavailable": exc.reason}
    files = [
        {"path": f.path, "status": f.status, "additions": f.insertions, "deletions": f.deletions}
        for f in diff.files
    ]
    rc, head, _ = _run_git(diff.worktree_path, ["rev-parse", "HEAD"])
    commits: list[dict[str, str]] = []
    if base:
        crc, cout, _ = _run_git(diff.worktree_path, ["log", "--format=%h%x09%s", f"{base}..HEAD"])
        commits = [
            dict(zip(("sha", "subject"), r.split("\t", 1), strict=False))
            for r in (cout.decode("utf-8", "replace").splitlines() if crc == 0 else [])
        ][:_MAX_COMMITS]
    return {
        **report,
        "head_commit": head.decode().strip() if rc == 0 else "",
        "files": files[:_MAX_FILES],
        "files_total": len(files),
        "additions": sum(f["additions"] for f in files),
        "deletions": sum(f["deletions"] for f in files),
        "commits": commits,
        "diff": diff.diff_text,
        "diff_truncated": diff.truncated,
    }


def report_answer(text: str, report: Mapping[str, Any], *, stopped_in_code: bool = False) -> str:
    """The child's own reply followed by the workspace facts, as readable Markdown."""
    lines = [text.strip() or "_The coding session ended without a reply._", ""]
    if stopped_in_code:
        lines += ["**Stopped** by the person in the Code session before the thread finished.", ""]
    repo = Path(str(report.get("repo_root") or report.get("worktree_path") or "")).name or "?"
    branch = report.get("branch")
    where = f"`{branch}` in `{repo}`" if branch else f"`{repo}`"
    if reason := report.get("changes_unavailable"):
        lines.append(f"**Changes** on {where}: unavailable ({reason}).")
    elif not report.get("files"):
        base = report.get("base_branch")
        lines.append(
            f"**Changes** on {where}: nothing `{base}` does not already have."
            if base and base != branch
            else f"**Changes** on {where}: no files changed."
        )
    else:
        total = report.get("files_total", 0)
        lines += [
            f"**Changes** on {where}: {total} file{'s' if total != 1 else ''}, +{report.get('additions', 0)} -{report.get('deletions', 0)}",
            "",
            "| File | Status | + | - |",
            "| --- | --- | ---: | ---: |",
            *(
                f"| `{f['path']}` | {_STATUS_WORDS.get(f['status'], f['status'])} | {f['additions']} | {f['deletions']} |"
                for f in report["files"]
            ),
        ]
    if commits := report.get("commits"):
        lines += ["", "**Commits**", *(f"- `{c['sha']}` {c.get('subject', '')}" for c in commits)]
    if checks := report.get("acceptance"):
        lines += [
            "",
            "**Acceptance checks**, as the task stated them",
            *(f"- `{c}`" for c in checks),
        ]
    if requests := report.get("requests"):
        lines += ["", "**Asked in the thread**", *(f"- {r}" for r in requests)]
    if commands := report.get("commands"):
        lines += ["", "**Commands run**"]
        for cmd in commands:
            code = cmd.get("exit_code")
            outcome = f"exit {code}" if code is not None else cmd.get("status") or "no exit code"
            line = " ".join(str(cmd["command"]).split())
            line = line if len(line) <= _COMMAND_CHARS else line[: _COMMAND_CHARS - 3] + "..."
            lines.append(f"- `{line.replace('`', "'")}` ({outcome})")
    return "\n".join(lines)
