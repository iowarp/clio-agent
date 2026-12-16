"""Core typed models, usage normalization, and error helpers for the ACP harness."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from clio_agent.gact.acp_errors import AcpError as AcpError

AuthMode = Literal["proxy", "native"]


def as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


@dataclass(frozen=True)
class AcpEngineSpec:
    id: str
    name: str
    command: str
    args: tuple[str, ...] = ()
    auth_mode: AuthMode = "native"
    supports_steer: bool = False
    supports_load: bool = True
    supports_images: bool = False
    alt_commands: tuple[str, ...] = ()
    home_dirs: tuple[str, ...] = ()
    auth_files: tuple[str, ...] = ()
    auth_env: tuple[str, ...] = ()
    env_overlay: tuple[tuple[str, str], ...] = ()
    loopback_port_flag: str = ""
    ask_mode: str = ""


@dataclass(frozen=True)
class AcpEngineStatus:
    spec: AcpEngineSpec
    available: bool
    resolved_binary: str | None = None
    unavailable_reason: str = ""
    auth_state: str = ""
    auth_detail: str = ""
    route: str = "local"
    version: str = ""
    reason_code: str = ""
    fix: str = ""


@dataclass(frozen=True)
class AcpUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float | None = None


@dataclass(frozen=True)
class AcpTurnResult:
    session_id: str
    acp_session_id: str
    stop_reason: str
    text: str
    tool_calls: tuple[dict[str, Any], ...] = ()
    usage: AcpUsage = field(default_factory=AcpUsage)
    steered: bool = False
    error: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class AcpSteerResult:
    accepted: bool
    delivery: str
    detail: str = ""
    reason: str = ""
    steer_id: int | None = None
    input_id: str = ""


@dataclass(frozen=True)
class AcpEngineSession:
    session_id: str
    cwd: str = ""
    title: str = ""
    updated_at: str = ""

    def to_wire(self) -> dict[str, str]:
        return {
            "session_id": self.session_id,
            "cwd": self.cwd,
            **({"title": self.title} if self.title else {}),
            **({"updated_at": self.updated_at} if self.updated_at else {}),
        }


@dataclass(frozen=True)
class AcpSessionReconciliation:
    held_session_id: str = ""
    held_present: bool | None = None
    untracked: tuple[AcpEngineSession, ...] = ()
    complete: bool = True

    def to_wire(self) -> dict[str, Any]:
        return {
            "held_session_id": self.held_session_id,
            "held_present": self.held_present,
            "untracked": [row.to_wire() for row in self.untracked],
            "complete": self.complete,
        }


def _num(raw: Mapping[str, Any], keys: tuple[str, ...], cast: Any, default: Any) -> Any:
    for key in keys:
        if (val := raw.get(key)) is not None and not isinstance(val, bool):
            try:
                return cast(val)
            except (TypeError, ValueError):
                continue
    return default


def int_from(raw: Mapping[str, Any], *keys: str) -> int:
    return int(_num(raw, keys, int, 0))


def normalize_acp_usage(raw: Mapping[str, Any] | None) -> AcpUsage:
    """Normalize usage payloads from ACP camelCase, short, or snake_case keys."""
    if not isinstance(raw, Mapping) or not raw:
        return AcpUsage()
    inp = int_from(raw, "inputTokens", "input_tokens", "input", "prompt_tokens")
    out = int_from(raw, "outputTokens", "output_tokens", "output", "completion_tokens")
    read = int_from(raw, "cacheReadTokens", "cache_read_tokens", "cacheRead", "cached_tokens")
    write = int_from(raw, "cacheWriteTokens", "cache_write_tokens", "cacheWrite")
    reas = int_from(raw, "reasoningTokens", "reasoning_tokens", "reasoning")
    tot = int_from(raw, "totalTokens", "total_tokens", "total") or (inp + out + read + write + reas)
    return AcpUsage(
        inp, out, read, write, reas, tot, _num(raw, ("costUsd", "cost_usd", "cost"), float, None)
    )


_USAGE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "total_tokens",
)


def add_usage(a: AcpUsage, b: AcpUsage) -> AcpUsage:
    cost = (
        None
        if a.cost_usd is None and b.cost_usd is None
        else (a.cost_usd or 0.0) + (b.cost_usd or 0.0)
    )
    return AcpUsage(**{f: getattr(a, f) + getattr(b, f) for f in _USAGE_FIELDS}, cost_usd=cost)


def subtract_usage(after: AcpUsage, before: AcpUsage) -> AcpUsage:
    cost = (
        (after.cost_usd or 0.0) - (before.cost_usd or 0.0) if after.cost_usd is not None else None
    )
    return AcpUsage(
        **{f: max(0, getattr(after, f) - getattr(before, f)) for f in _USAGE_FIELDS}, cost_usd=cost
    )


def merge_usage_by_model(
    existing: Mapping[str, Mapping[str, Any]] | None,
    model_ref: str,
    usage: AcpUsage,
) -> dict[str, dict[str, Any]]:
    """Merge ``usage`` into a ``Session.usage_by_model`` dict matching ``gact/fleet/spend.py``."""
    merged: dict[str, dict[str, Any]] = {str(k): dict(v) for k, v in (existing or {}).items()}
    key = model_ref.strip() or "unknown/unknown"
    prev = merged.get(key) or {}
    merged[key] = {
        "tokens_input": int(prev.get("tokens_input") or 0) + usage.input_tokens,
        "tokens_cached": int(prev.get("tokens_cached") or 0)
        + usage.cache_read_tokens
        + usage.cache_write_tokens,
        "tokens_output": int(prev.get("tokens_output") or 0) + usage.output_tokens,
        "cost_usd": round(float(prev.get("cost_usd") or 0.0) + float(usage.cost_usd or 0.0), 6),
        "turns": int(prev.get("turns") or 0) + 1,
        "turns_without_cost": int(prev.get("turns_without_cost") or 0)
        + int(usage.cost_usd is None),
    }
    return merged


def extract_acp_error_detail(error_obj: Any, stderr_tail: Sequence[str] = ()) -> str:
    """Extract a concise diagnostic string from an ACP JSON-RPC error object and stderr tail."""
    parts: list[str] = []
    if isinstance(error_obj, Mapping):
        message, code = str(error_obj.get("message") or "").strip(), error_obj.get("code")
        if message:
            parts.append(f"{message} (code={code})" if code is not None else message)
        for container_key in ("data", "_meta"):
            sub = error_obj.get(container_key)
            if isinstance(sub, Mapping):
                val = next(
                    (
                        sub[k]
                        for k in ("detail", "details", "error", "reason", "message")
                        if sub.get(k)
                    ),
                    None,
                )
                if val:
                    parts.append(str(val).strip())
            elif container_key == "data" and sub:
                parts.append(str(sub).strip())
    elif error_obj is not None and (text := str(error_obj).strip()):
        parts.append(text)
    if non_empty := [line.strip() for line in stderr_tail if line and line.strip()]:
        parts.append(f"stderr: {' | '.join(non_empty[-5:])}")
    return "; ".join(parts) if parts else "unknown ACP error"
