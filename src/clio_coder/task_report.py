"""Bounded Code task reports from the peer's actual calls and isolated Git checkout."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from clio_coder import git_ops
from clio_coder.types import CoderError


def prepare_task(binding: Mapping[str, Any], assignment: str | Mapping[str, Any]) -> dict[str, Any]:
    """Validate a CodeTask or workflow step before allocating a branch or starting an engine."""
    if isinstance(assignment, str):
        task = assignment
        try:
            value = json.loads(assignment)
        except json.JSONDecodeError:
            value = None
    else:
        task = ""
        value = assignment
    brief: dict[str, Any] = {"acceptance": []}
    if isinstance(value, Mapping) and set(value).intersection(
        {"task", "prompt", "instructions", "inputs"}
    ):
        requested = value.get("task", value.get("prompt", ""))
        if not isinstance(requested, str) or ("task" in value and "prompt" in value):
            raise CoderError("A coding brief needs a task", reason="invalid_coding_brief")
        task = requested
        for key in ("repo_path", "branch_name", "base_ref", "title", "instructions"):
            field = value.get(key, "")
            if key == "base_ref" and field is None:
                continue
            if not isinstance(field, str):
                raise CoderError(f"{key} must be text", reason="invalid_coding_brief")
            if key != "instructions" and field.strip():
                brief[key] = field.strip()
        if value.get("create_worktree", True) is not True:
            raise CoderError(
                "A delegated task requires an isolated worktree", reason="worktree_required"
            )
        if path := brief.get("repo_path"):
            repo = Path(binding.get("repo_root") or binding["cwd"]).resolve()
            if (repo / path).resolve() != repo:
                raise CoderError(
                    "The brief cannot change the delegated repository", reason="workspace_mismatch"
                )
        mode = value.get("approval_mode")
        if mode is not None:
            if mode not in ("ask", "auto-edits", "bypass"):
                raise CoderError("Invalid approval mode", reason="invalid_coding_brief")
            brief["approval_mode"] = mode
        if name := brief.get("branch_name"):
            leaf = "-".join(part for part in name.split("/") if part)
            if not leaf:
                raise CoderError("Missing branch name", reason="invalid_branch_name")
            if binding.get("worktree_path"):
                if binding["branch"].rsplit("/", 1)[-1] != leaf:
                    raise CoderError(
                        "Cannot switch a task's branch", reason="worktree_binding_changed"
                    )
            else:
                brief["branch"] = f"{git_ops.new_thread_branch().rsplit('/', 1)[0]}/{leaf}"
        if (
            binding.get("worktree_path")
            and brief.get("base_ref")
            and brief["base_ref"] != binding.get("base_branch")
        ):
            raise CoderError("Cannot switch a task's base", reason="worktree_binding_changed")
        for key in ("acceptance", "files", "context", "constraints"):
            items = value.get(key, [])
            if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
                raise CoderError(f"{key} must be a list of strings", reason="invalid_coding_brief")
            brief[key] = [i.strip() for i in items if i.strip()]
        if instructions := value.get("instructions"):
            task += f"\n\n{instructions}"
        if inputs := value.get("inputs"):
            brief["context"].append(
                "Quoted workflow inputs: " + json.dumps(inputs, ensure_ascii=False)
            )
        if extra := set(value) - {
            "task",
            "prompt",
            "title",
            "repo_path",
            "branch_name",
            "base_ref",
            "create_worktree",
            "approval_mode",
            "acceptance",
            "files",
            "context",
            "constraints",
            "instructions",
            "inputs",
        }:
            raise CoderError(
                f"Unsupported coding brief fields: {sorted(extra)}", reason="invalid_coding_brief"
            )
    if not task.strip():
        raise CoderError("A coding brief needs a task", reason="invalid_coding_brief")
    brief["objective"] = task.strip()
    return brief


def task_brief(binding: Mapping[str, Any], brief: Mapping[str, Any]) -> str:
    """Give the engine the objective, approved checkout facts and supplied checks."""
    repo = Path(binding["repo_root"])
    changes = git_ops.worktree_status(repo).files
    lines = [brief["objective"]]
    if changes or any(brief.get(key) for key in ("acceptance", "files", "context", "constraints")):
        lines.extend(
            (
                "",
                "From the CLIO conversation that delegated this work:",
                f"- Repository {repo}, branch {binding['branch']}, working in {binding['worktree_path']}",
            )
        )
        if changes:
            shown = ", ".join(f.path for f in changes[:10])
            lines.append(
                f"- Uncommitted changes in the original checkout ({shown}) are not copied into this worktree."
            )
        if files := brief.get("files"):
            lines.append("- Files named by the delegating agent: " + ", ".join(files))
        lines.extend(f"- Constraint: {c}" for c in brief.get("constraints", []))
        lines.extend(f"- Context: {c}" for c in brief.get("context", []))
        lines.extend(f"- Acceptance check, run it as written: `{c}`" for c in brief["acceptance"])
        lines.append("When done, say what you changed and which commands checked it.")
    return "\n".join(lines)


def commands_run(calls: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Extract command evidence from merged ACP calls, never infer an exit code."""
    commands: list[dict[str, Any]] = []
    for call in calls:
        raw = call.get("rawInput")
        result = call.get("rawOutput")
        result = result if isinstance(result, Mapping) else {}
        command = result.get("command") or (
            raw.get("command") if isinstance(raw, Mapping) else None
        )
        if call.get("kind") != "execute" and not command:
            continue
        output = "".join(
            inner["text"]
            for block in call.get("content") or ()
            if isinstance(block, Mapping)
            and isinstance(inner := block.get("content"), Mapping)
            and isinstance(inner.get("text"), str)
        )
        if not output:
            output = str(result.get("output") or result.get("stdout") or call.get("error") or "")
        exit_code = result.get("exit_code", result.get("exitCode"))
        row = {
            "command": str(command or call.get("title") or ""),
            "status": str(call.get("status") or ""),
            "exit_code": exit_code if type(exit_code) is int else None,
            "output": output[-600:],
        }
        if result.get("command") and not (isinstance(raw, Mapping) and raw.get("command")):
            started = next(
                (
                    r
                    for r in reversed(commands)
                    if r["command"] == row["command"] and r["exit_code"] is None
                ),
                None,
            )
            if started is not None:
                if not output or output.rstrip().endswith("... output truncated ..."):
                    row["output"] = started["output"]
                started.update(row)
                continue
        commands.append(row)
    return commands[-12:]


def task_report(
    binding: Mapping[str, Any],
    calls: Sequence[Mapping[str, Any]],
    context: Mapping[str, Any],
) -> dict[str, Any]:
    """Return the original answer/code contract including committed and untracked edits."""
    report = {
        **context,
        **{
            key: binding.get(key, "")
            for key in ("repo_root", "worktree_path", "branch", "base_branch", "base_commit")
        },
        "commands": commands_run(calls),
        "acceptance": binding.get("brief", {}).get("acceptance", []),
        "head_commit": "",
        "files": [],
        "files_total": 0,
        "additions": 0,
        "deletions": 0,
        "diff": "",
        "diff_truncated": False,
        "commits": [],
        "changes_unavailable": "",
    }
    lines = [
        report["reply"] or context.get("message") or "No reply from the coding session.",
        "",
        report["link"],
    ]
    base = report["base_commit"]
    try:
        if not report["worktree_path"] or not base:
            raise CoderError(
                "No isolated worktree or starting commit", reason="worktree_unavailable"
            )
        diff = git_ops.worktree_diff(report["worktree_path"], base_commit=base, max_bytes=24_000)
        status = git_ops.worktree_status(diff.worktree_path, base_commit=base)
        commits = git_ops.commits_since(diff.worktree_path, base)
        files = [
            {
                "path": f.path,
                "status": f.status,
                "additions": f.insertions,
                "deletions": f.deletions,
            }
            for f in diff.files
        ]
        report.update(
            branch=status.branch,
            head_commit=status.head_commit,
            files=files[:60],
            files_total=len(files),
            additions=sum(f.insertions for f in diff.files),
            deletions=sum(f.deletions for f in diff.files),
            commits=[{"sha": c.sha, "subject": c.subject} for c in commits[:20]],
            diff=diff.diff_text,
            diff_truncated=diff.truncated,
        )
        lines.append(
            f"Changes on `{status.branch}`: {len(files)} files, +{report['additions']} -{report['deletions']}."
        )
        lines.extend(f"- `{f['path']}` ({f['status']})" for f in report["files"])
        lines.extend(f"- `{c['sha'][:10]}` {c['subject']}" for c in report["commits"])
    except (CoderError, OSError) as exc:
        report["changes_unavailable"] = str(exc)
        lines.append(f"Changes unavailable: {exc}")
    if report["acceptance"]:
        lines.extend(("", "Requested checks:", *(f"- `{c}`" for c in report["acceptance"])))
    if report["commands"]:
        lines.extend(("", "Commands:"))
        for call in report["commands"]:
            code = call["exit_code"]
            outcome = f"exit {code}" if code is not None else call["status"] or "no exit code"
            lines.append(f"- `{call['command'][:120]}` ({outcome})")
    return {"answer": "\n".join(lines), "code": report}
