"""Codex request preflight, reasoning-summary and tool-argument options."""

from __future__ import annotations

import dataclasses

from dspy.lm15 import DocumentPart, ImagePart, Request

from clio_agent.providers.native_attachment_bounds import (
    base64_byte_length,
    check_block_bytes,
    check_total_bytes,
)


def check_media(request: Request) -> None:
    """Enforce individual and combined native attachment byte limits before sending.

    Raises:
        NativeAttachmentTooLargeError: An attachment or their combined size is too large.
    """
    total = 0
    for message in request.messages:
        for part in message.parts:
            for media in (part, *getattr(part, "content", ())):
                data = getattr(media, "data", None)
                if isinstance(media, ImagePart | DocumentPart) and data:
                    size = base64_byte_length(data)
                    if isinstance(media, ImagePart):
                        check_block_bytes("image", size, label=media.media_type)
                    else:
                        check_block_bytes("document", size, label=media.media_type)
                    total += size
    check_total_bytes(total)


def with_reasoning_summary(request: Request) -> Request:
    """Request the reasoning summary without changing the backend's effort default."""
    config = request.config
    if config.reasoning is not None:
        if config.reasoning.summary is not None:
            return request
        reasoning = dataclasses.replace(config.reasoning, summary="auto")
        return dataclasses.replace(request, config=dataclasses.replace(config, reasoning=reasoning))
    extensions = dict(config.extensions or {})
    extensions.setdefault("reasoning", {"summary": "auto"})
    return dataclasses.replace(request, config=dataclasses.replace(config, extensions=extensions))


def with_optional_tool_arguments(request: Request) -> Request:
    """Send function tools as non-strict, so an optional argument can be left out.

    The Responses API reads a function tool sent without ``strict`` as strict: every
    declared property becomes required, and the model fills each one it did not mean with
    an empty value (``""``, ``0``, ``[]``). That value reaches the tool as if it had been
    chosen: a desktop driver given ``"path": ""`` beside ``"name": "notepad"`` launched
    nothing (2026-12-16). With ``strict: false`` the model sends the arguments it means
    and the tool's own schema says which are required. A caller's own ``strict_tools``
    choice is kept.
    """
    if not request.tools:
        return request
    config = request.config
    extensions = dict(config.extensions or {})
    compat = dict(extensions.get("openai_responses_compat") or {})
    if "strict_tools" in compat:
        return request
    compat["strict_tools"] = "include"
    extensions["openai_responses_compat"] = compat
    return dataclasses.replace(request, config=dataclasses.replace(config, extensions=extensions))
