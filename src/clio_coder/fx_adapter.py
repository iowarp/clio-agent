"""The fx-specific parts of the coding agent's ACP connection."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from clio_coder.types import CoderError

if TYPE_CHECKING:
    from acp.schema import SystemPrompt

HOOK_KINDS = frozenset(
    "turn.start turn.end step.start step.end model.start model.admitted model.output_start "
    "model.end tool.start tool.end tool.result permission.start permission.end wait.start "
    "wait.end mcp.start mcp.request mcp.end delegation".split()
)
CONTEXT_LIMITS = frozenset(
    "skill_description_bytes skill_catalog_bytes skill_chunk_bytes skill_file_bytes "
    "mcp_description_bytes mcp_search_result_bytes mcp_server_instructions_bytes "
    "mcp_selected_schema_bytes project_instruction_file_bytes project_instructions_total_bytes "
    "image_adapter_output_bytes".split()
)
STOP_REASONS = {
    "refused": "refusal",
    "max_output_tokens": "max_tokens",
    "max_model_turns": "max_turn_requests",
}


def profile_settings() -> dict[str, Any]:
    """Validate engine context limits without depending on the host's config reader."""
    try:
        percent = os.environ.get("CLIO_CODE_FX_AUTO_COMPACT_PERCENT")
        limits = json.loads(os.environ.get("CLIO_CODE_FX_CONTEXT_LIMITS", "{}"))
        if percent is not None and int(percent) not in range(10, 81):
            raise ValueError("auto_compact_percent must be between 10 and 80")
        if not isinstance(limits, dict):
            raise ValueError("context_limits must be an object")
        for name, value in limits.items():
            if name not in CONTEXT_LIMITS or not re.fullmatch(r"[0-9]+|off", str(value).lower()):
                raise ValueError(f"Invalid context limit {name!r}")
    except ValueError as exc:
        raise CoderError(str(exc), reason="engine_setting_invalid") from exc
    return ({"context_limits": limits} if limits else {}) | (
        {"auto_compact_percent": int(percent)} if percent is not None else {}
    )


def hook_frame(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Project only the v1 timing fields. Never pass captured content to the host."""
    kind, step, ts = (raw.get(k) for k in ("type", "stepIndex", "timestamp"))
    if raw.get("contentCaptured") is not False:
        return {"reason": "hook_content_not_disabled"}
    if (
        type(raw.get("version")) is int
        and raw["version"] == 1
        and isinstance(kind, str)
        and kind in HOOK_KINDS
        and type(step) is int
        and 0 <= step < 2**53
        and type(ts) is int
        and 0 <= ts < 2**48
    ):
        return {"event": kind, "step": step, "timestamp": ts}
    return {"reason": "unsupported_hook_frame"}


def session_servers(servers: Sequence[Any] | None) -> list[Any]:
    """The client's MCP servers, always loaded and never shared with another fx session."""
    out = []
    for server in servers or ():
        meta = dict(server.field_meta or {})
        meta["fx"] = {"alwaysLoaded": True, **meta.get("fx", {}), "shared": False}
        out.append(server.model_copy(update={"field_meta": meta}))
    return out


def session_prompt(workspace: Mapping[str, Any], given: SystemPrompt | None) -> SystemPrompt:
    """Tell a new session who follows it and where it works, after what the client says.

    Only on creation: a session that is loaded has been told.
    """
    from acp.schema import SystemPrompt, TextContentBlock  # noqa: PLC0415 - loads the whole SDK

    lines = (
        [
            "This session is a CLIO Code thread. The person follows it in CLIO, which asks them "
            "before the actions their approval settings gate; a call that comes back refused was declined there."
        ]
        if workspace
        else ["This is a standalone clio-coder session. Its ACP client handles permissions."]
    )
    wt, repo = workspace.get("worktree_path"), workspace.get("repo_root")
    if wt and repo and wt != repo:
        branch = workspace.get("branch")
        lines.append(
            f"The working directory is the thread's own git worktree{f' on branch {branch}' if branch else ''}; "
            f"the person's checkout at {repo} is separate, and commits land on the thread's branch."
        )
    return SystemPrompt(
        mode=given.mode if given else "append",
        content=[
            *(given.content if given else ()),
            TextContentBlock(type="text", text=" ".join(lines)),
        ],
    )


def command_output(update: dict[str, Any]) -> None:
    """Expose execution evidence to both the shared ACP transcript and the task report."""
    result = update.pop("command_result")
    raw = update.get("rawOutput")
    if not isinstance(result, dict):
        if raw is None:
            update["rawOutput"] = result
        return
    if isinstance(raw, dict):
        result = {**raw, **result}
    elif isinstance(raw, str):
        result.setdefault("output", raw)
    if not result.get("output") and isinstance(result.get("output_delta"), str):
        result["output"] = result["output_delta"]
    update["rawOutput"] = result


def steer_meta(meta: Mapping[str, Any]) -> dict[str, Any]:
    """Translate the negotiated ACP extension into fx's prompt steering form."""
    out = {key: value for key, value in meta.items() if key != "steering"}
    out["fx"] = {"steer": True}
    identity = (meta.get("steering") or {}).get("inputId")
    if isinstance(identity, str) and re.fullmatch(r"[0-9A-Za-z._-]{1,128}", identity):
        out["fx"]["inputId"] = identity
    return out


def steer_result(result: Mapping[str, Any]) -> dict[str, str]:
    """Distinguish a live injection, an independently executed prompt and a drop."""
    delivery = (result.get("_meta") or {}).get("fx", {}).get("steering")
    if delivery == "absorbed":
        return {"outcome": "injected"}
    if delivery == "dropped":
        return {"outcome": "promptRequired"}
    if delivery == "next_turn" or result.get("stopReason") == "end_turn":
        return {"outcome": "startedNewTurn"}
    return {"outcome": "unconfirmed"}
