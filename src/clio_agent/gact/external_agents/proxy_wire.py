"""Wire-protocol metering, error shaping, and SSE stream helpers for the model proxy."""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from clio_agent.providers.codex.errors import is_usage_limit_error
from clio_agent.providers.http_wire import WireProtocol

QUOTA_CODE = "insufficient_quota"
_UNMETERED = frozenset({"subscription", "free"})
_TRY_AGAIN = re.compile(r"try again in\s*(\d+(?:\.\d+)?)\s*(ms|s|sec|seconds?)\b", re.I)
_END_EVENTS: dict[str, tuple[str, ...]] = {
    "openai-responses": ("response.completed", "response.incomplete", "response.failed"),
    "anthropic-messages": ("message_stop",),
}


@dataclass(frozen=True)
class ProxyUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float | None = None


def add_usage(a: ProxyUsage, b: ProxyUsage) -> ProxyUsage:
    cost = (
        None
        if a.cost_usd is None and b.cost_usd is None
        else round((a.cost_usd or 0.0) + (b.cost_usd or 0.0), 8)
    )
    return ProxyUsage(
        input_tokens=a.input_tokens + b.input_tokens,
        output_tokens=a.output_tokens + b.output_tokens,
        cache_read_tokens=a.cache_read_tokens + b.cache_read_tokens,
        cache_write_tokens=a.cache_write_tokens + b.cache_write_tokens,
        reasoning_tokens=a.reasoning_tokens + b.reasoning_tokens,
        total_tokens=a.total_tokens + b.total_tokens,
        cost_usd=cost,
    )


def int_from(mapping: Mapping[str, Any], *keys: str) -> int:
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    return 0


class UsageMeter:
    """Accumulates token usage from a JSON response body or SSE lines."""

    def __init__(self, protocol: WireProtocol) -> None:
        self.protocol = protocol
        self._latest: dict[str, Any] = {}

    def feed(self, payload: Mapping[str, Any]) -> None:
        usage = payload.get("usage")
        if not isinstance(usage, Mapping):
            usage = next(
                (
                    inner["usage"]
                    for k in ("message", "response")
                    if isinstance(inner := payload.get(k), Mapping)
                    and isinstance(inner.get("usage"), Mapping)
                ),
                None,
            )
        if isinstance(usage, Mapping):
            self._latest.update(usage)

    def feed_sse_line(self, line: str) -> None:
        if (
            not (stripped := line.strip()).startswith("data:")
            or not (data := stripped[5:].strip())
            or data == "[DONE]"
        ):
            return
        with contextlib.suppress(json.JSONDecodeError):
            if isinstance(payload := json.loads(data), Mapping):
                self.feed(payload)

    def usage(self, *, model_id: str, billing: str) -> ProxyUsage:
        u = self._latest
        if not u:
            return ProxyUsage()
        in_d = u.get("prompt_tokens_details") or u.get("input_tokens_details") or {}
        out_d = u.get("completion_tokens_details") or u.get("output_tokens_details") or {}
        if self.protocol == "anthropic-messages":
            cr, cw, inc = (
                int_from(u, "cache_read_input_tokens"),
                int_from(u, "cache_creation_input_tokens"),
                int_from(u, "input_tokens"),
            )
        else:
            cr, cw = int_from(in_d, "cached_tokens"), int_from(in_d, "cache_write_tokens")
            inc = max(0, int_from(u, "prompt_tokens", "input_tokens") - cr - cw)
        out = int_from(u, "completion_tokens", "output_tokens")
        usage = ProxyUsage(
            inc, out, cr, cw, int_from(out_d, "reasoning_tokens"), inc + cr + cw + out
        )
        rep = u.get("cost", u.get("cost_usd"))
        if isinstance(rep, int | float) and not isinstance(rep, bool):
            cost: float | None = float(rep)
        elif billing in _UNMETERED:
            cost = None
        else:
            from clio_agent.providers.handshake.sources.litellm_catalog import (  # noqa: PLC0415
                lookup_litellm_info,
            )

            info = found[1] if (found := lookup_litellm_info(model_id, allow_fetch=False)) else {}
            pi, po = info.get("input_cost_per_token"), info.get("output_cost_per_token")
            if (
                isinstance(pi, int | float)
                and not isinstance(pi, bool)
                and isinstance(po, int | float)
                and not isinstance(po, bool)
            ):
                cost = round(
                    inc * float(pi)
                    + cr * float(info.get("cache_read_input_token_cost") or pi)
                    + cw * float(info.get("cache_creation_input_token_cost") or pi)
                    + out * float(po),
                    8,
                )
            else:
                cost = None
        return replace(usage, cost_usd=cost)


def error_body(protocol: WireProtocol, code: str, message: str) -> dict[str, Any]:
    if protocol == "anthropic-messages":
        return {"type": "error", "error": {"type": code, "message": message}}
    return {"error": {"message": message, "type": code, "code": code, "param": None}}


def _payload(body: bytes) -> Mapping[str, Any]:
    try:
        parsed = json.loads(body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return parsed if isinstance(parsed, Mapping) else {}


def upstream_reason(status: int, body: bytes) -> str:
    payload = _payload(body)
    error = payload.get("error")
    names_quota = isinstance(error, Mapping) and QUOTA_CODE in {
        str(error.get("code") or ""),
        str(error.get("type") or ""),
    }
    if status == 401:
        return "upstream_unauthorized"
    if status == 403:
        return "upstream_forbidden"
    if is_usage_limit_error(payload) or names_quota:
        return "upstream_plan_limit"
    if status == 429:
        return "upstream_rate_limited"
    return "upstream_server_error" if status >= 500 else "upstream_rejected"


def is_transient(status: int) -> bool:
    return status == 429 or (500 <= status <= 599 and status not in (501, 505))


def quota_body(protocol: WireProtocol, body: bytes) -> bytes:
    error = _payload(body).get("error")
    message = str(error.get("message") or "") if isinstance(error, Mapping) else ""
    shaped = error_body(protocol, QUOTA_CODE, message or "the account's plan limit is reached")
    return json.dumps(shaped).encode("utf-8")


@dataclass(frozen=True)
class StreamFailure:
    reason: str
    code: str
    message: str
    retry_after_s: float | None = None


def _retry_after(error: Mapping[str, Any], message: str, header: str | None) -> float | None:
    for key in ("retry_after", "retry_after_seconds", "resets_in_seconds"):
        if isinstance(v := error.get(key), int | float) and not isinstance(v, bool):
            return float(v)
    if header:
        with contextlib.suppress(ValueError):
            return float(header)
    if match := _TRY_AGAIN.search(message):
        amount = float(match.group(1))
        return amount / 1000 if match.group(2).lower() == "ms" else amount
    return None


def stream_failure(data: str, retry_after_header: str | None = None) -> StreamFailure | None:
    if '"error' not in data and "response.failed" not in data:
        return None
    try:
        payload = json.loads(data)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, Mapping):
        return None
    kind = str(payload.get("type") or "")
    if kind == "response.failed":
        resp = payload.get("response")
        err = resp.get("error") if isinstance(resp, Mapping) else None
        error: Mapping[str, Any] | None = err if isinstance(err, Mapping) else {"code": kind}
    else:
        err = payload.get("error")
        error = err if isinstance(err, Mapping) else (payload if kind == "error" else None)
    if error is None:
        return None
    code = str(error.get("code") or error.get("type") or "stream_error")
    msg, low = str(error.get("message") or code)[:300], code.lower()
    reason = (
        "upstream_plan_limit"
        if is_usage_limit_error({"error": error}) or low == QUOTA_CODE
        else "upstream_overloaded"
        if "overload" in low
        else "upstream_rate_limited"
        if "rate_limit" in low
        else "upstream_stream_error"
    )
    return StreamFailure(reason, code, msg, _retry_after(error, msg, retry_after_header))


def ends_stream(protocol: WireProtocol, data: str) -> bool:
    if data == "[DONE]":
        return True
    if not any(m in data for m in _END_EVENTS.get(protocol, ('"finish_reason"',))):
        return False
    try:
        payload = json.loads(data)
    except json.JSONDecodeError:
        return False
    if not isinstance(payload, Mapping):
        return False
    if protocol in _END_EVENTS:
        return payload.get("type") in _END_EVENTS[protocol]
    choices = payload.get("choices")
    return isinstance(choices, list) and any(
        isinstance(c, Mapping) and c.get("finish_reason") for c in choices
    )


def upstream_message(body: bytes) -> str:
    err = _payload(body).get("error")
    return (
        str(err.get("message") or err.get("type") or "")[:300]
        if isinstance(err, Mapping)
        else body[:300].decode("utf-8", "replace")
    )


def upstream_error_fields(body: bytes, retry_after_header: str | None) -> dict[str, str | float]:
    raw_err = _payload(body).get("error")
    err = raw_err if isinstance(raw_err, Mapping) else {}
    fields: dict[str, str | float] = {}
    if code := str(err.get("code") or err.get("type") or ""):
        fields["upstream_code"] = code
    if (retry := _retry_after(err, upstream_message(body), retry_after_header)) is not None:
        fields["retry_after_s"] = retry
    return fields


class ReasoningPin:
    """Keep Responses reasoning items consistent between ``output_item.done`` and ``response.completed``."""

    def __init__(self) -> None:
        self._done: dict[int, Mapping[str, Any]] = {}

    def line(self, line: str) -> str:
        stripped = line.strip()
        if not stripped.startswith("data:") or '"reasoning"' not in stripped:
            return line
        try:
            payload = json.loads(stripped[5:])
        except json.JSONDecodeError:
            return line
        if not isinstance(payload, Mapping):
            return line
        if payload.get("type") == "response.output_item.done":
            item, idx = payload.get("item"), payload.get("output_index")
            if isinstance(item, Mapping) and item.get("type") == "reasoning" and type(idx) is int:
                self._done[idx] = item
            return line
        resp = payload.get("response")
        if not isinstance(resp, Mapping):
            return line
        output = resp.get("output")
        if not isinstance(output, list):
            return line
        pinned = [
            self._done.get(i, item)
            if isinstance(item, Mapping)
            and item.get("type") == "reasoning"
            and self._done.get(i, {}).get("id") == item.get("id")
            else item
            for i, item in enumerate(output)
        ]
        if pinned == output:
            return line
        return "data: " + json.dumps(
            {**payload, "response": {**resp, "output": pinned}}, separators=(",", ":")
        )
