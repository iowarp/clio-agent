"""Pure payload validation and error extraction for Codex Responses API requests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.providers.codex.request_options import (
    check_media as _check_media,
)
from clio_agent.providers.codex.request_options import (
    with_optional_tool_arguments as _with_optional_tool_arguments,
)
from clio_agent.providers.codex.request_options import (
    with_reasoning_summary as _with_reasoning_summary,
)

DISALLOWED_TOP_LEVEL_FIELDS: frozenset[str] = frozenset(
    {
        "background",
        "conversation",
        "max_output_tokens",
        "max_tool_calls",
        "metadata",
        "moderation",
        "prompt",
        "prompt_cache_retention",
        "safety_identifier",
        "temperature",
        "top_logprobs",
        "top_p",
        "truncation",
        "user",
        "previous_response_id",
    }
)

ALLOWED_TOOL_TYPES: frozenset[str] = frozenset(
    {
        "function",
        "custom",
        "web_search",
        "web_search_preview",
    }
)


def validate_codex_payload(payload: Mapping[str, Any]) -> None:
    """Validate an outgoing Responses API JSON payload before network submission.

    ChatGPT plan usage on ``POST https://api.openai.com/v1/responses`` rejects
    unsupported top-level parameters, non-streaming or stored requests,
    system-role items inside ``input``, and disallowed built-in tool types.

    Raises:
        ValueError: When any wire contract rule is violated.
    """
    forbidden = sorted(key for key in payload if key in DISALLOWED_TOP_LEVEL_FIELDS)
    if forbidden:
        joined = ", ".join(forbidden)
        raise ValueError(f"Codex Responses API forbids top-level parameter(s): {joined}")

    if payload.get("store") is not False:
        raise ValueError("Codex Responses API requires store=False")

    if payload.get("stream") is not True:
        raise ValueError("Codex Responses API requires stream=True")

    input_items = payload.get("input")
    if not isinstance(input_items, list):
        raise ValueError("Codex Responses API requires input to be a list")

    instructions = payload.get("instructions")
    if "instructions" not in payload or not isinstance(instructions, str):
        raise ValueError("Codex Responses API requires top-level instructions to be a string")

    for idx, item in enumerate(input_items):
        if isinstance(item, Mapping) and item.get("role") == "system":
            raise ValueError(
                f"Codex Responses API forbids role='system' in input[{idx}]; "
                "pass system instructions via top-level instructions"
            )

    tools = payload.get("tools")
    if tools is not None:
        if not isinstance(tools, list):
            raise ValueError("Codex Responses API requires tools to be a list")
        for idx, tool in enumerate(tools):
            tool_type = tool.get("type") if isinstance(tool, Mapping) else None
            if not isinstance(tool_type, str) or tool_type not in ALLOWED_TOOL_TYPES:
                raise ValueError(
                    f"Codex Responses API forbids tools[{idx}] type {tool_type!r}; "
                    f"allowed types: {', '.join(sorted(ALLOWED_TOOL_TYPES))}"
                )


def _error_message(payload: dict[str, Any]) -> str:
    error = payload.get("error") or (payload.get("response") or {}).get("error") or {}
    return str(error.get("message") or "") if isinstance(error, dict) else ""


def _error_code(payload: dict[str, Any]) -> str:
    error = payload.get("error") or (payload.get("response") or {}).get("error") or {}
    return str(error.get("code") or "") if isinstance(error, dict) else ""


__all__ = [
    "ALLOWED_TOOL_TYPES",
    "DISALLOWED_TOP_LEVEL_FIELDS",
    "validate_codex_payload",
    "_check_media",
    "_with_optional_tool_arguments",
    "_with_reasoning_summary",
    "_error_message",
    "_error_code",
]
