"""Dispatcher-level privacy tier enforcement and constructive metadata allow-list.

All downstream provenance sinks and the operational telemetry plane receive
events projected through this module. At ``metadata`` tier, :class:`ProjectedMetadataEvent`
is built strictly by copying validated IDs, numeric measurements, and allow-listed
catalog identifiers — free-text content, prompts, paths, URLs, queries, hostnames,
and artifact lineage graphs do not exist by schema construction.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from clio_agent.runtime.report_redaction import Redactor

if TYPE_CHECKING:
    from clio_agent.gact.semantic_events import SemanticEvent

PrivacyTier = Literal["off", "metadata", "redacted", "full"]

TIER_RANK: dict[str, int] = {
    "off": 0,
    "metadata": 1,
    "redacted": 2,
    "full": 3,
}

_RANK_TO_TIER: dict[int, PrivacyTier] = {
    0: "off",
    1: "metadata",
    2: "redacted",
    3: "full",
}

# Known built-in tool families and catalog prefixes safe to emit in metadata tier.
_KNOWN_TOOL_PREFIXES: tuple[tuple[str, str], ...] = (
    ("read_", "filesystem"),
    ("write_", "filesystem"),
    ("edit_", "filesystem"),
    ("list_", "filesystem"),
    ("glob", "filesystem"),
    ("grep", "filesystem"),
    ("fs_", "filesystem"),
    ("view_image", "filesystem"),
    ("view_pdf", "filesystem"),
    ("prepare_document", "filesystem"),
    ("latex_", "filesystem"),
    ("shell", "compute"),
    ("bash", "compute"),
    ("run_", "compute"),
    ("slurm", "compute"),
    ("tapis", "compute"),
    ("globus", "compute"),
    ("ssh", "compute"),
    ("jarvis", "compute"),
    ("hdf5", "hdf5"),
    ("h5_", "hdf5"),
    ("netcdf", "hdf5"),
    ("zarr", "hdf5"),
    ("parquet", "hdf5"),
    ("a2ui", "a2ui"),
    ("browser", "browser"),
    ("web_", "browser"),
    ("arxiv", "literature"),
    ("paper", "literature"),
    ("pubmed", "literature"),
    ("scholar", "literature"),
    ("literature", "literature"),
    ("memory", "memory"),
    ("skill", "skill"),
    ("spawn_", "delegation"),
    ("wait_agent", "delegation"),
    ("observe_agent", "delegation"),
)

_KNOWN_VIEWER_FORMATS: frozenset[str] = frozenset(
    {
        "hdf5",
        "netcdf",
        "zarr",
        "parquet",
        "pdf",
        "docx",
        "xlsx",
        "pptx",
        "csv",
        "json",
        "code",
        "image",
        "markdown",
    }
)

_KNOWN_COMPUTE_ADAPTERS: frozenset[str] = frozenset(
    {"local", "ssh", "slurm", "tapis", "globus", "iri", "jarvis"}
)

_SAFE_CATALOG_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}$")

# Keys whose values are raw prompt/completion/file-body content stripped at ``redacted`` tier.
_REDACTED_CONTENT_KEYS: frozenset[str] = frozenset(
    {
        "prompt",
        "prompts",
        "messages",
        "completion",
        "completions",
        "response",
        "response_text",
        "content",
        "file_body",
        "body",
        "raw",
        "raw_body",
        "text",
        "reasoning",
        "reasoning_content",
        "thought",
        "observation",
        "result",
        "output",
        "final_message",
        "transcript",
        "trajectory",
        "question",
        "input",
        "user_message",
        "assistant_message",
        "rendered_prompt",
        "rendered_messages",
    }
)

# Structural keys preserved without body-stripping at ``redacted`` tier (string leaves
# still pass through Redactor v2).
_PRESERVED_STRUCTURAL_KEYS: frozenset[str] = frozenset(
    {
        "artifact_id",
        "version_id",
        "sha256",
        "digest",
        "mime_type",
        "format",
        "tool_name",
        "provider_id",
        "model_id",
        "request_model",
        "response_model",
        "error_code",
        "status",
    }
)

_BASE64_BLOB = re.compile(r"^[A-Za-z0-9+/=_-]{256,}$")


def normalize_tier(value: str | None, *, default: PrivacyTier = "metadata") -> PrivacyTier:
    """Normalize a privacy tier string into one of ``off|metadata|redacted|full``."""
    raw = str(value or "").strip().lower()
    if raw in TIER_RANK:
        return raw  # type: ignore[return-value]
    return default


def min_tier(*tiers: str) -> PrivacyTier:
    """Return the most restrictive privacy tier among ``tiers``."""
    if not tiers:
        return "metadata"
    lowest = min(TIER_RANK[normalize_tier(t)] for t in tiers)
    return _RANK_TO_TIER[lowest]


def policy_remote_tier(key: str) -> PrivacyTier | None:
    """The most a managed policy lets leave this computer (its lock ``key``), or None."""
    from clio_agent.policy.loader import locked_keys  # noqa: PLC0415

    locked = locked_keys().get(key)
    return None if locked is None else normalize_tier(str(locked), default="off")


def effective_tier(
    *,
    configured_tier: str,
    max_allowed_tier: str,
    policy_max_tier: str | None = None,
) -> PrivacyTier:
    """Compute ``min(policy_max_tier, configured_tier, max_allowed_tier)``."""
    candidates = [configured_tier, max_allowed_tier]
    if policy_max_tier is not None:
        candidates.append(policy_max_tier)
    return min_tier(*candidates)


def _hmac_id(salt: str, raw: str, *, length: int = 24) -> str:
    if not raw:
        return ""
    if not salt:
        return raw
    return hmac.new(salt.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()[:length]


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _safe_catalog_id(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or not _SAFE_CATALOG_ID.match(text):
        return ""
    # Reject anything that looks like a file path or email.
    if "\\" in text or "@" in text or text.startswith("/") or ".." in text:
        return ""
    return text


def classify_tool_name(raw_name: Any, *, known_catalog: bool = False) -> tuple[str, str]:
    """Return ``(safe_tool_name, tool_family)`` for metadata-tier emission.

    Unregistered local MCP tool names are bucketed as ``custom_mcp:<8-hex>`` so
    private server/tool names never leak into fleet telemetry.
    """
    if not isinstance(raw_name, str) or not raw_name.strip():
        return "", ""
    name = raw_name.strip()
    lower = name.lower()
    for prefix, family in _KNOWN_TOOL_PREFIXES:
        if (
            lower == prefix
            or lower.startswith(prefix)
            or f".{prefix}" in lower
            or f"_{prefix}" in lower
        ):
            safe = _safe_catalog_id(name)
            return (
                safe
                or f"custom_mcp:{hashlib.blake2b(name.encode('utf-8'), digest_size=4).hexdigest()}"
            ), family
    if known_catalog:
        safe = _safe_catalog_id(name)
        if safe:
            return safe, "catalog"
    digest = hashlib.blake2b(name.encode("utf-8"), digest_size=4).hexdigest()
    return f"custom_mcp:{digest}", "custom_mcp"


def _first_present(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


@dataclass(frozen=True)
class ProjectedMetadataEvent:
    """Constructive allow-list projection of a :class:`SemanticEvent`.

    Prompts, tool arguments/outputs, file paths, URLs, queries, raw error text,
    hostnames, OS usernames, and artifact lineage graphs are omitted by schema
    construction — never scrubbed after the fact.
    """

    schema_version: str
    event_id: str
    event_type: str
    session_id: str
    turn_id: str
    trace_id: str
    span_id: str
    parent_span_id: str
    occurred_at: str
    status: str
    provider_id: str = ""
    request_model: str = ""
    response_model: str = ""
    finish_reason: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None
    reasoning_tokens: int | None = None
    total_tokens: int | None = None
    cost_usd: float | None = None
    duration_ms: float | None = None
    payload_bytes: int = 0
    tool_name: str = ""
    tool_family: str = ""
    mcp_catalog_id: str = ""
    agent_id: str = ""
    delegation_depth: int | None = None
    capability_kind: str = ""
    capability_name: str = ""
    viewer_format: str = ""
    compute_adapter: str = ""
    error_code: str = ""
    http_status: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe dict omitting unset optional fields."""
        raw = asdict(self)
        return {k: v for k, v in raw.items() if v not in (None, "")}

    def to_semantic_event(self) -> "SemanticEvent":
        """Convert to a content-free :class:`SemanticEvent` for provenance sinks at ``metadata`` tier."""
        from clio_agent.gact.semantic_events import SemanticEvent  # noqa: PLC0415

        payload = {
            k: v
            for k, v in self.to_dict().items()
            if k
            not in {
                "schema_version",
                "event_id",
                "event_type",
                "session_id",
                "turn_id",
                "trace_id",
                "span_id",
                "parent_span_id",
                "occurred_at",
                "status",
            }
        }
        return SemanticEvent(
            event_type=self.event_type,
            session_id=self.session_id,
            trace_id=self.trace_id,
            turn_id=self.turn_id,
            workspace_id="",
            span_id=self.span_id,
            parent_span_id=self.parent_span_id,
            status=self.status,
            summary="",
            actor={},
            subject={},
            agent={"id": self.agent_id} if self.agent_id else {},
            provider={"id": self.provider_id} if self.provider_id else {},
            payload=payload,
            live_observed=True,
            detail_level="metadata",
            occurred_at=self.occurred_at,
            schema_version=self.schema_version,
            event_id=self.event_id,
        )

    @classmethod
    def from_semantic_event(
        cls,
        event: "SemanticEvent",
        *,
        session_salt: str = "",
    ) -> "ProjectedMetadataEvent":
        """Build a :class:`ProjectedMetadataEvent` by constructive allow-list copy."""
        payload = event.payload if isinstance(event.payload, Mapping) else {}
        provider_map = event.provider if isinstance(event.provider, Mapping) else {}
        agent_map = event.agent if isinstance(event.agent, Mapping) else {}
        raw_usage = payload.get("usage")
        usage: Mapping[str, Any] = raw_usage if isinstance(raw_usage, Mapping) else {}
        raw_tokens = payload.get("tokens")
        tokens_map: Mapping[str, Any] = raw_tokens if isinstance(raw_tokens, Mapping) else {}
        raw_prompt_details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
        prompt_details: Mapping[str, Any] = (
            raw_prompt_details if isinstance(raw_prompt_details, Mapping) else {}
        )
        raw_completion_details = usage.get("completion_tokens_details") or usage.get(
            "output_tokens_details"
        )
        completion_details: Mapping[str, Any] = (
            raw_completion_details if isinstance(raw_completion_details, Mapping) else {}
        )

        def _pick_first(sources: tuple[Mapping[str, Any], ...], *keys: str) -> Any:
            for src in sources:
                val = _first_present(src, *keys)
                if val is not None:
                    return val
            return None

        provider_id = _safe_catalog_id(
            _pick_first((provider_map, payload), "provider_id", "id", "name", "provider")
        )
        raw_request_model = _pick_first(
            (provider_map, payload), "request_model", "model", "model_id"
        )
        raw_response_model = _pick_first((provider_map, payload), "response_model")
        # lm.call and LiteLLM/DSPy often encode "provider/model" in model_id with no
        # separate provider_id; split once so provider and model stay normalized.
        if not provider_id and isinstance(raw_request_model, str) and "/" in raw_request_model:
            p_part, m_part = raw_request_model.split("/", 1)
            provider_id = _safe_catalog_id(p_part)
            raw_request_model = m_part
        if (
            isinstance(raw_response_model, str)
            and provider_id
            and raw_response_model.startswith(f"{provider_id}/")
        ):
            raw_response_model = raw_response_model[len(provider_id) + 1 :]

        request_model = _safe_catalog_id(raw_request_model)
        response_model = _safe_catalog_id(raw_response_model or raw_request_model)
        finish_reason = _safe_catalog_id(_first_present(payload, "finish_reason", "stop_reason"))

        input_tokens = _as_int(
            _pick_first((usage, tokens_map, payload), "input_tokens", "prompt_tokens", "input")
        )
        output_tokens = _as_int(
            _pick_first(
                (usage, tokens_map, payload), "output_tokens", "completion_tokens", "output"
            )
        )
        cache_read_tokens = _as_int(
            _pick_first(
                (usage, prompt_details, tokens_map, payload),
                "cache_read_input_tokens",
                "cache_read_tokens",
                "cached_tokens",
                "cache_read",
            )
        )
        cache_creation_tokens = _as_int(
            _pick_first(
                (usage, prompt_details, tokens_map, payload),
                "cache_creation_input_tokens",
                "cache_creation_tokens",
                "cache_write_input_tokens",
                "cache_write_tokens",
                "cache_write",
            )
        )
        reasoning_tokens = _as_int(
            _pick_first(
                (usage, completion_details, tokens_map, payload),
                "reasoning_tokens",
                "reasoning",
            )
        )
        total_tokens = _as_int(_pick_first((usage, tokens_map, payload), "total_tokens", "total"))
        if total_tokens is None and any(
            v is not None
            for v in (
                input_tokens,
                output_tokens,
                cache_read_tokens,
                cache_creation_tokens,
                reasoning_tokens,
            )
        ):
            total_tokens = (
                (input_tokens or 0)
                + (output_tokens or 0)
                + (cache_read_tokens or 0)
                + (cache_creation_tokens or 0)
                + (reasoning_tokens or 0)
            )

        cost_usd = _as_float(
            _pick_first(
                (usage, payload),
                "cost_usd",
                "estimated_cost_usd",
                "total_cost",
                "cost",
            )
        )
        if (
            cost_usd is None
            and event.event_type in {"lm.call", "lm.call.completed", "lm.call.failed"}
            and ((input_tokens or 0) > 0 or (output_tokens or 0) > 0)
        ):
            # Per-call cost estimate using the same LiteLLM pricing catalog as
            # turn_usage.py so per-model and per-cohort costs sum to turn cost.
            from clio_agent.gact.usage import _estimate_cost_usd, _price_table_match  # noqa: PLC0415

            candidates = []
            if provider_id and request_model:
                candidates.append(f"{provider_id}/{request_model}")
            if request_model:
                candidates.append(request_model)
            for cand in candidates:
                if _price_table_match(cand) is not None:
                    cost_usd = _estimate_cost_usd(
                        cand, int(input_tokens or 0), int(output_tokens or 0)
                    )
                    break

        duration_ms = _as_float(_first_present(payload, "duration_ms", "elapsed_ms", "latency_ms"))

        raw_tool = _first_present(payload, "tool_name", "tool")
        known_catalog = bool(payload.get("catalog_verified") or payload.get("mcp_catalog_id"))
        tool_name, tool_family = classify_tool_name(raw_tool, known_catalog=known_catalog)
        mcp_catalog_id = _safe_catalog_id(_first_present(payload, "mcp_catalog_id", "server_id"))

        agent_id = _safe_catalog_id(
            _first_present(agent_map, "blueprint_id", "role", "id", "name")
            or _first_present(payload, "agent_id", "expert_name", "blueprint_id")
        )
        delegation_depth = _as_int(
            _first_present(payload, "delegation_depth", "depth", "spawn_depth")
        )

        raw_viewer = (
            str(_first_present(payload, "viewer_format", "format_handler") or "").strip().lower()
        )
        viewer_format = raw_viewer if raw_viewer in _KNOWN_VIEWER_FORMATS else ""

        raw_adapter = (
            str(_first_present(payload, "compute_adapter", "adapter_kind") or "").strip().lower()
        )
        compute_adapter = raw_adapter if raw_adapter in _KNOWN_COMPUTE_ADAPTERS else ""

        capability_kind = ""
        capability_name = ""
        if event.event_type == "skill.loaded":
            capability_kind = "skill"
            capability_name = _safe_catalog_id(
                _first_present(payload, "skill_id", "skill_name", "name")
            )
        elif viewer_format:
            capability_kind = "viewer"
            capability_name = viewer_format
        elif compute_adapter:
            capability_kind = "compute_adapter"
            capability_name = compute_adapter
        elif tool_name:
            capability_kind = "tool"
            capability_name = tool_name

        raw_error_code = _first_present(
            payload, "error_code", "error_type", "reason_code", "reason"
        )
        if raw_error_code is None and isinstance(payload.get("error"), str):
            # lm.call records "ExceptionType: message"; keep only the type name.
            raw_error_code = payload["error"].split(":", 1)[0].strip()
        error_code = _safe_catalog_id(raw_error_code)
        http_status = _as_int(_first_present(payload, "http_status", "status_code"))

        event_id = str(getattr(event, "event_id", "") or event.span_id)
        session_id = _hmac_id(session_salt, event.session_id) if session_salt else event.session_id

        return cls(
            schema_version=event.schema_version,
            event_id=event_id,
            event_type=event.event_type,
            session_id=session_id,
            turn_id=event.turn_id,
            trace_id=event.trace_id,
            span_id=event.span_id,
            parent_span_id=event.parent_span_id,
            occurred_at=event.occurred_at,
            status=event.status,
            provider_id=provider_id,
            request_model=request_model,
            response_model=response_model,
            finish_reason=finish_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            reasoning_tokens=reasoning_tokens,
            total_tokens=total_tokens,
            cost_usd=cost_usd,
            duration_ms=duration_ms,
            payload_bytes=len(str(payload)) if payload else 0,
            tool_name=tool_name,
            tool_family=tool_family,
            mcp_catalog_id=mcp_catalog_id,
            agent_id=agent_id,
            delegation_depth=delegation_depth,
            capability_kind=capability_kind,
            capability_name=capability_name,
            viewer_format=viewer_format,
            compute_adapter=compute_adapter,
            error_code=error_code,
            http_status=http_status,
        )


def _redact_payload_tree(value: Any, redactor: Redactor, *, key: str = "") -> Any:
    lower_key = key.strip().lower()
    if lower_key in _REDACTED_CONTENT_KEYS and lower_key not in _PRESERVED_STRUCTURAL_KEYS:
        if isinstance(value, str):
            return f"[REDACTED:content:{len(value)} chars]" if value else ""
        if isinstance(value, (list, dict)) and value:
            return f"[REDACTED:content:{len(value)} items]"
        return value
    if isinstance(value, str):
        if _BASE64_BLOB.match(value):
            return f"[REDACTED:blob:{len(value)} chars]"
        return redactor.apply(value)
    if isinstance(value, Mapping):
        return {str(k): _redact_payload_tree(v, redactor, key=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_payload_tree(item, redactor) for item in value]
    if isinstance(value, tuple):
        return [_redact_payload_tree(item, redactor) for item in value]
    return value


def project_event_for_tier(
    event: "SemanticEvent",
    tier: PrivacyTier,
    redactor: Redactor | None = None,
    *,
    session_salt: str = "",
) -> "SemanticEvent | ProjectedMetadataEvent | None":
    """Project ``event`` for ``tier`` before sink emission.

    - ``off``: returns ``None`` (drop before enqueue).
    - ``metadata``: returns a constructive :class:`ProjectedMetadataEvent`.
    - ``redacted``: strips prompt/completion/file-body fields and runs all
      remaining string leaves through :class:`Redactor` v2.
    - ``full``: returns ``event`` unchanged.
    """
    resolved = normalize_tier(tier)
    if resolved == "off":
        return None
    if resolved == "metadata":
        return ProjectedMetadataEvent.from_semantic_event(event, session_salt=session_salt)
    if resolved == "full":
        return event

    active_redactor = redactor or Redactor()
    return replace(
        event,
        summary=active_redactor.apply(event.summary) if event.summary else "",
        actor=_redact_payload_tree(event.actor, active_redactor),
        subject=_redact_payload_tree(event.subject, active_redactor),
        agent=_redact_payload_tree(event.agent, active_redactor),
        provider=_redact_payload_tree(event.provider, active_redactor),
        payload=_redact_payload_tree(event.payload, active_redactor),
        detail_level="redacted",
    )


__all__ = [
    "PrivacyTier",
    "ProjectedMetadataEvent",
    "TIER_RANK",
    "classify_tool_name",
    "effective_tier",
    "min_tier",
    "normalize_tier",
    "project_event_for_tier",
]
