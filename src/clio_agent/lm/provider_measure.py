"""The provider's own measure of a prompt, and the limit it enforces against it.

Some providers enforce their prompt limit on their own count of what they hold, not
on the tokens they bill, and some admit less than their model list reports. GitHub
Copilot counts about 1.4x its billed input on long tool histories, cuts its history
when its count passes its limit, and lists ``max_prompt_tokens`` 1,050,000 for
gpt-6.2-sol while it refuses above 272,000 (t3n-12, ``sess_b69037939b41``). A
summary sized from the listed window was sent whole and refused at 408,060 tokens.

An engine that knows the provider's count puts it under :data:`CONTEXT_TOKENS_KEY`
and :data:`CONTEXT_LIMIT_KEY` on the end event's ``provider_data``, or on a refusal's
``provider_data`` attribute (:func:`attach_reading`). Every clio LM call is observed
(:func:`observe_call`, from :mod:`clio_agent.lm.call_trace`): the latest limit and the
characters per provider token of each model are kept for the process, so

- the harness sizes the context from what the provider counts
  (:func:`clio_agent.gact.runtime.context_tokens._last_prompt_tokens`);
- the context window is bounded by the limit the provider enforces
  (:func:`enforced_window`), not only by what it lists;
- a request built to fit (the compaction summary,
  :func:`clio_agent.gact.compaction_stages.fold_to_fit`) is sized in the provider's
  own count before it is sent (:func:`chars_per_token`).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "CONTEXT_LIMIT_KEY",
    "CONTEXT_TOKENS_KEY",
    "MEDIA_CHARS",
    "MEDIA_TYPES",
    "Measure",
    "attach_reading",
    "chars_per_token",
    "enforced_window",
    "measure_of",
    "observe_call",
    "part_chars",
    "provider_prompt_reading",
    "request_chars",
]

#: The provider's own count of the prompt it held for the call.
CONTEXT_TOKENS_KEY = "context_tokens"
#: The prompt limit the provider enforces against that count.
CONTEXT_LIMIT_KEY = "context_limit"
#: Estimated characters of one attached image or document.
MEDIA_CHARS = 6_000
#: Part types counted as one attachment of :data:`MEDIA_CHARS`.
MEDIA_TYPES = frozenset({"image", "audio", "video", "document", "binary"})


@dataclass(frozen=True)
class Measure:
    """What a provider last reported for one model: its limit, and the characters of
    clio's request per token of its own count (``0``: no request measured)."""

    limit: int
    chars_per_token: float


_LOCK = threading.Lock()
_MEASURES: dict[str, Measure] = {}


def _reading(data: Any) -> tuple[int, int] | None:
    if not isinstance(data, Mapping):
        return None
    tokens, limit = data.get(CONTEXT_TOKENS_KEY), data.get(CONTEXT_LIMIT_KEY)
    if isinstance(tokens, int) and isinstance(limit, int) and tokens > 0 and limit > 0:
        return tokens, limit
    return None


def provider_prompt_reading(source: Any) -> tuple[int, int] | None:
    """``(tokens, limit)`` the provider reported for a response's prompt, or for the
    prompt it refused (the exception or any exception it was raised from), or None."""
    seen: set[int] = set()
    while source is not None and id(source) not in seen:
        seen.add(id(source))
        if (reading := _reading(getattr(source, "provider_data", None))) is not None:
            return reading
        if not isinstance(source, BaseException):
            return None
        source = source.__cause__ or source.__context__
    return None


def attach_reading(exc: BaseException, tokens: int, limit: int) -> BaseException:
    """Put the provider's count and limit on a refusal (``exc.provider_data``)."""
    if tokens > 0 and limit > 0:
        exc.provider_data = {CONTEXT_TOKENS_KEY: tokens, CONTEXT_LIMIT_KEY: limit}  # type: ignore[attr-defined]
    return exc


def request_chars(request: Any) -> int:
    """Characters of a typed request as a provider holds it: system, tool schemas and
    messages (an attachment counts :data:`MEDIA_CHARS`)."""
    system = getattr(request, "system", None) or ""
    if not isinstance(system, str):
        system = "".join(getattr(p, "text", "") or "" for p in system)
    total = len(system)
    for tool in getattr(request, "tools", None) or ():
        total += len(json.dumps(getattr(tool, "parameters", None) or {}, default=str))
        total += len(str(getattr(tool, "name", ""))) + len(
            str(getattr(tool, "description", "") or "")
        )
    for message in getattr(request, "messages", None) or ():
        for part in getattr(message, "parts", ()):
            total += part_chars(part)
    return total


def part_chars(part: Any) -> int:
    """Characters of one message part as a provider holds it (an attachment counts
    :data:`MEDIA_CHARS`)."""
    kind = str(getattr(part, "type", ""))
    if kind in MEDIA_TYPES:
        return MEDIA_CHARS
    if kind == "tool_call":
        return len(str(part.name)) + len(json.dumps(dict(part.input), default=str))
    if kind == "tool_result":
        return len(str(part.name)) + sum(part_chars(p) for p in part.content)
    return len(getattr(part, "text", "") or "")


def observe_call(model: str, request: Any, source: Any) -> tuple[int, int] | None:
    """Keep what the provider reported for one call of ``model`` (its response, or
    its refusal); return the reading."""
    reading = provider_prompt_reading(source)
    if reading is None or not model:
        return reading
    tokens, limit = reading
    chars = request_chars(request) if request is not None else 0
    with _LOCK:
        known = _MEASURES.get(model)
        rate = chars / tokens if chars else (known.chars_per_token if known else 0.0)
        _MEASURES[model] = Measure(limit=limit, chars_per_token=rate)
    return reading


def measure_of(*models: str) -> Measure | None:
    """The latest measure of the first of ``models`` that has one."""
    with _LOCK:
        return next((_MEASURES[m] for m in models if m in _MEASURES), None)


def enforced_window(window: int, *models: str) -> int:
    """``window`` bounded by the limit the provider last enforced for the model."""
    measure = measure_of(*models)
    if measure is None:
        return window
    return min(window, measure.limit) if window > 0 else measure.limit


def chars_per_token(default: float, *models: str) -> float:
    """Characters per provider token for sizing a request: the measured rate when it
    is denser than ``default``, else ``default``."""
    measure = measure_of(*models)
    if measure is None or measure.chars_per_token <= 0:
        return default
    return min(default, measure.chars_per_token)
