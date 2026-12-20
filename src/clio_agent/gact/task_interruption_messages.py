"""Plain-language notices for tasks and turns interrupted by a restart or disconnect.

Every notice names what was running (from the task's recorded description, label, kind,
or arguments), explains that it stopped or lost contact when CLIO restarted, and tells
the person what they can check or do next without exposing internal process or store
jargon.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.arc.task_types import TaskSnapshot

_GENERIC_DESCRIPTIONS = frozenset(
    {
        "",
        "bash",
        "shell bash",
        "shell_bash",
        "run python",
        "run_python",
        "run code",
        "run_code",
        "run code task",
        "run_code_task",
        "connected data download",
        "connected_data_download",
        "connected data index",
        "connected_data_index",
        "connected data connect",
        "connected_data_connect",
    }
)

_LEGACY_JARGON_MARKERS = (
    "previous memory-backed runtime is gone",
    "inspect effects before deliberately retrying",
    "acceptance identity is unknown",
    "task state is uncertain; inspect effects",
    "original native root is unavailable",
    "original memory runtime visibility is unconfirmed",
    "original acceptance identity is unknown",
    "native backend configuration changed; original work was not resubmitted",
    "local observation retired for shutdown; the provider job remains unconfirmed",
    "retained context and confirmed input",
    "retained assignment details are unavailable",
    "sessionstart observation hooks were interrupted",
)


def is_legacy_jargon_notice(text: str) -> bool:
    """Whether ``text`` uses pre-plain-language internal recovery jargon."""
    lowered = text.strip().casefold()
    return bool(lowered) and any(marker in lowered for marker in _LEGACY_JARGON_MARKERS)


def read_submission_arguments(history: Any, task: TaskSnapshot) -> dict[str, Any]:
    """Best-effort read of ``task.submission``'s recorded tool arguments."""
    if history is None or task.submission is None:
        return {}
    try:
        raw = history.read_content(task.submission)
    except Exception:  # noqa: BLE001 - display formatting never fails recovery
        return {}
    if isinstance(raw, Mapping):
        args = raw.get("arguments")
        if isinstance(args, Mapping):
            return dict(args)
    return {}


def _snippet(raw: str, *, limit: int = 64) -> str:
    """Single-line bounded snippet safe to wrap in backticks or quotes."""
    first = next((line.strip() for line in raw.splitlines() if line.strip()), "")
    cleaned = " ".join(first.replace("`", "'").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3].rstrip() + "..."


def _meaningful_description(task: TaskSnapshot) -> str:
    """Return ``task.description`` when it adds detail beyond the bare tool name."""
    if task.description_missing:
        return ""
    desc = " ".join((task.description or "").split())
    tool_words = (task.tool or "").replace("_", " ").strip().casefold()
    if desc.casefold() in _GENERIC_DESCRIPTIONS or desc.casefold() == tool_words:
        return ""
    for prefix in (f"{task.tool}:", f"{tool_words}:"):
        if prefix != ":" and desc.casefold().startswith(prefix.casefold()):
            desc = desc[len(prefix) :].strip()
            break
    return desc


def describe_task_subject(
    task: TaskSnapshot,
    arguments: Mapping[str, Any] | None = None,
    *,
    capitalized: bool = True,
) -> str:
    """Name what was running in everyday words, using recorded task details."""
    args = arguments or {}
    article = "A" if capitalized else "a"
    desc = _meaningful_description(task)

    if task.kind == "Shell":
        arg_desc = args.get("description")
        custom = desc or (arg_desc.strip() if isinstance(arg_desc, str) else "")
        if custom:
            return f'{article} background shell command ("{_snippet(custom)}")'
        command = args.get("command")
        if isinstance(command, str) and command.strip():
            return f"{article} background shell command (`{_snippet(command)}`)"
        return f"{article} background shell command"

    if task.kind == "Code":
        arg_desc = args.get("description")
        custom = desc or (arg_desc.strip() if isinstance(arg_desc, str) else "")
        if custom:
            return f'{article} background Python script ("{_snippet(custom)}")'
        for key in ("script_path", "path"):
            path = args.get(key)
            if isinstance(path, str) and path.strip():
                return f"{article} background Python script (`{_snippet(path)}`)"
        return f"{article} background Python script"

    if task.kind == "Download":
        target = desc
        if not target:
            for key in ("target", "path", "url", "query"):
                val = args.get(key)
                if isinstance(val, str) and val.strip():
                    target = val.strip()
                    break
        if target:
            return f"{article} file download (`{_snippet(target)}`)"
        return f"{article} file download"

    if task.kind == "Indexing":
        folder = desc
        if not folder:
            for key in ("root", "path", "target"):
                val = args.get(key)
                if isinstance(val, str) and val.strip():
                    folder = val.strip()
                    break
        lead = "Folder" if capitalized else "folder"
        if folder:
            return f"{lead} indexing (`{_snippet(folder)}`)"
        return f"{lead} indexing"

    if task.kind == "MCP":
        tool_name = (task.label or task.tool or "").strip()
        server = (task.backend.server if task.backend is not None else "").strip()
        if tool_name and server:
            lead = "The" if capitalized else "the"
            return (
                f"{lead} `{_snippet(tool_name, limit=40)}` tool on `{_snippet(server, limit=32)}`"
            )
        if tool_name:
            lead = "Tool" if capitalized else "tool"
            return f"{lead} `{_snippet(tool_name, limit=40)}`"
        return f"{article} tool call"

    if task.kind == "Subagent":
        label = (task.label or "").strip()
        if label and label.casefold() != "subagent":
            lead = "Background" if capitalized else "background"
            return f'{lead} agent "{_snippet(label, limit=48)}"'
        return f"{article} background agent"

    if task.kind == "Session":
        lead = "This" if capitalized else "this"
        return f"{lead} conversation's previous reply"

    if task.kind == "Question":
        lead = "An" if capitalized else "an"
        return f"{lead} open question"

    label = (task.label or desc).strip()
    if label:
        lead = "Background" if capitalized else "background"
        return f'{lead} task "{_snippet(label, limit=48)}"'
    return f"{article} background task"


def task_follow_up_hint(task: TaskSnapshot, *, capitalized: bool = True) -> str:
    """Actionable next step for the person after ``task`` stopped or lost contact."""
    if task.kind == "Shell":
        text = (
            "check any files it changed or servers it started, or send a message to run it again."
        )
    elif task.kind == "Code":
        text = "check any files or outputs it wrote, or send a message to run it again."
    elif task.kind == "Download":
        text = "check the destination folder before starting the download again."
    elif task.kind == "Indexing":
        text = "send a message if you want to finish indexing."
    elif task.kind == "Subagent":
        text = "send a message to continue, run it again, or cancel it."
    elif task.kind == "Session":
        text = "send a message whenever you want to continue."
    else:
        text = "check whether its changes already took effect, or send a message to run it again."
    return text[0].upper() + text[1:] if capitalized else text


def native_interrupted_message(
    task: TaskSnapshot, arguments: Mapping[str, Any] | None = None
) -> str:
    """Notice for an in-process task that stopped when CLIO restarted."""
    subject = describe_task_subject(task, arguments)
    hint = task_follow_up_hint(task)
    return f"{subject} stopped when CLIO restarted. {hint}"


def native_uncertain_message(
    task: TaskSnapshot,
    reason: str,
    arguments: Mapping[str, Any] | None = None,
) -> str:
    """Notice when CLIO cannot confirm a built-in task's state across a restart/shutdown."""
    subject = describe_task_subject(task, arguments)
    subject_lower = describe_task_subject(task, arguments, capitalized=False)
    hint = task_follow_up_hint(task)
    hint_lower = task_follow_up_hint(task, capitalized=False)
    if reason == "unavailable_root":
        return (
            f"{subject} could not be reconnected after CLIO restarted because its built-in "
            f"runner is unavailable. {hint}"
        )
    if reason == "unconfirmed_runtime":
        return (
            f"{subject} was started by another CLIO process whose status could not be "
            "confirmed, so CLIO did not run it again. Check whether it is still running "
            "before retrying."
        )
    if reason == "unknown_acceptance":
        return (
            f"CLIO restarted while starting {subject_lower}, before confirming whether it "
            f"began. CLIO did not run it again; {hint_lower}"
        )
    if reason == "backend_changed":
        return (
            f"{subject} was not reconnected after CLIO restarted because its runner settings "
            f"changed. CLIO did not run it again; {hint_lower}"
        )
    if reason == "provider_shutdown":
        return (
            f"CLIO stopped while watching {subject_lower}. The remote transfer may still be "
            "running; check its destination or status before starting it again."
        )
    return f"{subject} stopped reporting its status after CLIO restarted. {hint}"


def external_cut_off_message(task: TaskSnapshot, arguments: Mapping[str, Any] | None = None) -> str:
    """Notice for an external tool call cut off when CLIO restarted."""
    subject = describe_task_subject(task, arguments)
    return (
        f"{subject} stopped when CLIO restarted before the server replied. "
        "CLIO did not run it again; check whether its changes already took effect "
        "before retrying."
    )


def task_notice_fallback_message(
    task: TaskSnapshot,
    *,
    uncertain: bool,
    arguments: Mapping[str, Any] | None = None,
) -> str:
    """Default human/mail summary for a task without an explicit result message."""
    if uncertain:
        subject = describe_task_subject(task, arguments)
        hint = task_follow_up_hint(task)
        return (
            f"{subject} stopped reporting its status, so CLIO could not confirm whether it "
            f"finished. {hint}"
        )
    if task.status == "interrupted":
        return native_interrupted_message(task, arguments)
    subject = describe_task_subject(task, arguments)
    return f"{subject} {task.status.replace('_', ' ')}."


def humanize_task_message(history: Any, task: TaskSnapshot, text: str) -> str:
    """Upgrade legacy internal-jargon recovery text using ``task``'s recorded facts."""
    cleaned = " ".join(text.split())
    if cleaned and not is_legacy_jargon_notice(cleaned):
        return cleaned
    lowered = cleaned.casefold()
    args = read_submission_arguments(history, task)
    if "original native root is unavailable" in lowered:
        return native_uncertain_message(task, "unavailable_root", args)
    if "original memory runtime visibility is unconfirmed" in lowered:
        return native_uncertain_message(task, "unconfirmed_runtime", args)
    if "original acceptance identity is unknown" in lowered:
        return native_uncertain_message(task, "unknown_acceptance", args)
    if "native backend configuration changed" in lowered:
        return native_uncertain_message(task, "backend_changed", args)
    if "local observation retired for shutdown" in lowered:
        return native_uncertain_message(task, "provider_shutdown", args)
    if "acceptance identity is unknown" in lowered and task.kind == "MCP":
        return external_cut_off_message(task, args)
    if task.status == "task_state_uncertain":
        return task_notice_fallback_message(task, uncertain=True, arguments=args)
    if task.status == "interrupted":
        return native_interrupted_message(task, args)
    if cleaned:
        return task_notice_fallback_message(task, uncertain=True, arguments=args)
    return ""
