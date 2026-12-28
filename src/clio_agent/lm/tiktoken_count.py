"""Direct tiktoken counting for OpenAI-native models without importing ``litellm``.

Why this exists
---------------
``gact.runtime.context_tokens`` and ``gact.usage`` only invoke a tokenizer for
tiktoken-native OpenAI models (every other family uses the ~4-chars/token
heuristic). Previously those paths ran ``import litellm`` purely to call
``litellm.token_counter(...)``, paying ~7 s and ~188 MB RSS for LiteLLM's
import graph on Windows even when the active provider never uses LiteLLM,
while still loading the same tiktoken rank file underneath.

This leaf module calls ``tiktoken`` directly against LiteLLM's already-vendored
offline tokenizer cache (repaired via :mod:`clio_agent.lm.tiktoken_vendored`
without importing ``litellm``). Callers that reach it from the asyncio event
loop run it via :func:`clio_agent.gact.off_loop.join_off_loop` so cold rank-map
materialisation never stalls the server loop and never spawns orphanable worker
subprocesses.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterable, Mapping
from typing import Any

from clio_agent.lm.tiktoken_vendored import litellm_vendored_dir, repair_vendored_rank_files

_cache_lock = threading.Lock()
_cache_ready = False

# OpenAI model families whose authoritative BPE is ``o200k_base`` when a newer
# alias is not yet in tiktoken's static ``MODEL_PREFIX_TO_ENCODING`` table.
_O200K_PREFIXES = (
    "gpt-4o",
    "chatgpt-4o",
    "gpt-4.1",
    "gpt-4.5",
    "gpt-5",
    "o1",
    "o3",
    "o4",
    "codex",
)


def _ensure_vendored_cache() -> None:
    """Repair and expose LiteLLM's vendored tiktoken cache without importing litellm."""

    global _cache_ready
    if _cache_ready:
        return
    with _cache_lock:
        if _cache_ready:
            return
        repair_vendored_rank_files()
        if not os.environ.get("TIKTOKEN_CACHE_DIR"):
            custom = os.environ.get("CUSTOM_TIKTOKEN_CACHE_DIR")
            if custom:
                os.environ["TIKTOKEN_CACHE_DIR"] = custom
            else:
                vendored = litellm_vendored_dir()
                if vendored is not None and vendored.is_dir():
                    os.environ["TIKTOKEN_CACHE_DIR"] = str(vendored)
        _cache_ready = True


def _bare_model_name(model: str) -> str:
    return (
        str(model or "").strip().lower().rsplit("/", 1)[-1].removeprefix("cc-").removeprefix("ft:")
    )


def _encoding_for_model(model: str) -> Any:
    """Return the tiktoken ``Encoding`` for an OpenAI-family ``model``."""

    _ensure_vendored_cache()
    import tiktoken  # noqa: PLC0415

    bare = _bare_model_name(model)
    try:
        return tiktoken.encoding_for_model(bare)
    except KeyError:
        if any(bare.startswith(prefix) for prefix in _O200K_PREFIXES):
            return tiktoken.get_encoding("o200k_base")
        return tiktoken.get_encoding("cl100k_base")


def _encode_len(enc: Any, text: str) -> int:
    if not text:
        return 0
    return len(enc.encode(text, disallowed_special=()))


def count_text_tokens(model: str, text: str) -> int:
    """Count tiktoken BPE tokens in ``text`` for an OpenAI-family ``model``."""

    if not text:
        return 0
    return _encode_len(_encoding_for_model(model), text)


def _message_field(message: Any, key: str) -> Any:
    if isinstance(message, Mapping):
        return message.get(key)
    return getattr(message, key, None)


_MEDIA_BLOCK_TYPES = frozenset(
    {
        "image_url",
        "input_image",
        "image",
        "document",
        "input_file",
        "file",
        "input_audio",
        "audio",
        "video",
    }
)
_MEDIA_PAYLOAD_KEYS = frozenset({"image_url", "input_audio", "inline_data", "file_data", "source"})
# Bounded non-text token allowances (OpenAI low-detail 85-token base, 1-tile 255-token
# default) so inline base64 images/documents never inflate counts as raw text.
_LOW_DETAIL_MEDIA_TOKENS = 85
_DEFAULT_MEDIA_BLOCK_TOKENS = 255
_MAX_UNKNOWN_BLOCK_CHARS = 512


def _media_block_tokens(block: Mapping[str, Any]) -> int:
    detail = block.get("detail")
    if detail is None and isinstance(block.get("image_url"), Mapping):
        detail = block["image_url"].get("detail")
    if str(detail or "").strip().lower() == "low":
        return _LOW_DETAIL_MEDIA_TOKENS
    return _DEFAULT_MEDIA_BLOCK_TOKENS


def _looks_like_data_uri(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("data:") and ";base64," in value[:80]


def _count_content_block(enc: Any, block: Any) -> int:
    if isinstance(block, str):
        if _looks_like_data_uri(block):
            return _DEFAULT_MEDIA_BLOCK_TOKENS
        return _encode_len(enc, block)
    if isinstance(block, Mapping):
        block_type = str(block.get("type") or "").strip().lower()
        if block_type in _MEDIA_BLOCK_TYPES or any(key in block for key in _MEDIA_PAYLOAD_KEYS):
            return _media_block_tokens(block)
        text = block.get("text")
        if isinstance(text, str):
            return _encode_len(enc, text)
        nested = block.get("content")
        if isinstance(nested, (str, list, tuple)):
            return _count_content_tokens(enc, nested)
        if any(_looks_like_data_uri(val) for val in block.values()):
            return _DEFAULT_MEDIA_BLOCK_TOKENS
        # Unknown non-text structured block: bound fallback so binary fields never explode.
        summary = json.dumps(block, default=str)[:_MAX_UNKNOWN_BLOCK_CHARS]
        return _encode_len(enc, summary)
    if block is None:
        return 0
    text_attr = getattr(block, "text", None)
    if isinstance(text_attr, str):
        return _encode_len(enc, text_attr)
    if getattr(block, "media_type", None) or getattr(block, "data", None) is not None:
        return _DEFAULT_MEDIA_BLOCK_TOKENS
    return _encode_len(enc, str(block)[:_MAX_UNKNOWN_BLOCK_CHARS])


def _count_content_tokens(enc: Any, content: Any) -> int:
    if isinstance(content, str):
        return _encode_len(enc, content)
    if isinstance(content, (list, tuple)):
        return sum(_count_content_block(enc, block) for block in content)
    if content is not None:
        return _count_content_block(enc, content)
    return 0


def _count_tool_calls_tokens(enc: Any, tool_calls: Any) -> int:
    if not isinstance(tool_calls, (list, tuple)):
        return 0
    total = 0
    for call in tool_calls:
        if isinstance(call, Mapping):
            fn = call.get("function")
            call_id = call.get("id")
        else:
            fn = getattr(call, "function", None)
            call_id = getattr(call, "id", None)
        if call_id:
            total += _encode_len(enc, str(call_id))
        if isinstance(fn, Mapping):
            name = fn.get("name")
            args = fn.get("arguments")
        else:
            name = getattr(fn, "name", None)
            args = getattr(fn, "arguments", None)
        if name:
            total += _encode_len(enc, str(name))
        if args is not None:
            total += _encode_len(
                enc, args if isinstance(args, str) else json.dumps(args, default=str)
            )
    return total


def count_message_tokens(model: str, messages: Iterable[Any]) -> int:
    """Estimate OpenAI chat-message tokens using ``tiktoken`` directly.

    Uses OpenAI's standard chat framing (3 tokens per message, +1 when a
    message carries ``name``, +3 reply priming) and bounded allowances for
    non-text media blocks, without importing ``litellm``.
    """

    enc = _encoding_for_model(model)
    total = 3  # assistant reply priming
    for message in messages or ():
        total += 3  # per-message framing
        role = _message_field(message, "role")
        if role:
            total += _encode_len(enc, str(role))
        name = _message_field(message, "name")
        if name:
            total += 1 + _encode_len(enc, str(name))
        total += _count_content_tokens(enc, _message_field(message, "content"))
        total += _count_tool_calls_tokens(enc, _message_field(message, "tool_calls"))
    return total


__all__ = ["count_message_tokens", "count_text_tokens"]
