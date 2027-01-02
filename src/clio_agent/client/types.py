"""Typed wire shapes for the GACT v1 API, as a *client* sees them.

These models are re-declared here (rather than imported from
``clio_agent.gact.types``) on purpose: importing the server's types
module drags in the whole gact server package (FastAPI app, ARC
schema, …), and the SDK must stay a pure client. Field names and JSON
keys mirror the reconciled contract (``gact-tui/contract/SPEC.md``)
and ``clio_agent/gact/types.py`` exactly; only the client-relevant
subset is declared.

Forward compatibility (SPEC §2): every model tolerates and preserves
unknown fields (``extra="allow"``), so a newer backend never breaks
deserialization.

Example:
    >>> sess = Session.model_validate({"id": "sess_1", "workspace_id": "ws_default",
    ...                                "title": "t", "created_at": "…", "updated_at": "…"})
    >>> sess.status
    'idle'
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _WireModel(BaseModel):
    """Base for all SDK wire shapes: unknown fields are preserved."""

    model_config = ConfigDict(extra="allow")


# --------------------------------------------------------------------------- #
# §14 — error envelope
# --------------------------------------------------------------------------- #


class ErrorInfo(_WireModel):
    """SPEC §14.1 typed error envelope.

    ``code`` is the machine-readable taxonomy tag (open set). On the wire it is
    ``error`` (v0.1 backends sent ``code``, which is read too), and that name keeps
    working: ``info.code`` and ``info.error`` are the same value.
    """

    error: str = ""
    message: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    recoverable: bool = False
    retry_after_s: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _read_code(cls, data: Any) -> Any:
        if isinstance(data, dict) and "code" in data and "error" not in data:
            return {**{k: v for k, v in data.items() if k != "code"}, "error": data["code"]}
        return data

    @property
    def code(self) -> str:
        """The machine-readable tag, e.g. ``run_limit_reached``."""

        return self.error


# --------------------------------------------------------------------------- #
# §3 — health + capabilities
# --------------------------------------------------------------------------- #


class Integration(_WireModel):
    """One subsystem row in ``/v1/health.integrations[]`` (SPEC §3.4).

    ``name``/``status``/``detail`` are the back-compat triple every
    reader already parses. The richer optional fields (#800) carry the
    full doctor detail (``clio_agent.gact.types.Integration`` widened it
    at the wire) so ``client.health().integrations`` renders the same
    columns as the server's ``render_doctor_report`` — summary, config
    source, endpoint, next action. All additive and default ``None`` so
    older backends (which omit them) still deserialize.
    """

    name: str
    status: str  # "ready" | "degraded" | "unavailable"
    detail: str = ""
    summary: str | None = None
    config_source: str | None = None
    next_action: str | None = None
    endpoint: str | None = None
    required: bool = True


class Health(_WireModel):
    """GET /v1/health — SPEC §3.4.

    Note the carve-out: an unavailable backend answers 503 with this
    body (not an error envelope); the SDK returns it typed either way.
    """

    healthy: bool
    uptime_s: int = 0
    overall_status: str | None = None
    integrations: list[Integration] = Field(default_factory=list)


class BackendInfo(_WireModel):
    name: str = ""
    version: str = ""
    vendor: str = ""
    homepage: str = ""


class TransportFlags(_WireModel):
    events_sse: bool = False
    events_websocket: bool = False


class AuthInfo(_WireModel):
    schemes: list[str] = Field(default_factory=list)
    current: str = ""


class Capabilities(_WireModel):
    """GET /v1/capabilities — SPEC §3.3.

    ``capabilities`` is kept as an open mapping (flags are an open,
    vendor-extensible set); probe it through :meth:`supports` which
    encodes the capability-truth rule: a flag absent from the map is
    unsupported, exactly like a flag advertised ``False``.

    Example:
        >>> caps = client.capabilities()
        >>> if caps.supports("session_branching"):
        ...     client.sessions.fork(sid)
    """

    contract_version: str = ""
    backend: BackendInfo = Field(default_factory=BackendInfo)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    transports: TransportFlags = Field(default_factory=TransportFlags)
    auth: AuthInfo = Field(default_factory=AuthInfo)
    extensions: list[dict[str, Any]] = Field(default_factory=list)

    def supports(self, flag: str) -> bool:
        """True only when ``flag`` is advertised truthy (SPEC §3.3).

        Vendor ``x_clio_*`` flags may carry non-boolean values (e.g.
        ``"best_effort"``); any truthy value counts as supported.
        """

        return bool(self.capabilities.get(flag, False))

    def flag(self, name: str, default: Any = None) -> Any:
        """Raw capability value (for richer-than-boolean vendor flags)."""

        return self.capabilities.get(name, default)


# --------------------------------------------------------------------------- #
# §4.1 — workspaces
# --------------------------------------------------------------------------- #


class Workspace(_WireModel):
    """SPEC §4.1 — a project root grouping sessions."""

    id: str
    name: str = ""
    root_path: str = ""
    storage_root: str = ""
    created_at: str = ""
    updated_at: str = ""
    config: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# §4.2 — sessions
# --------------------------------------------------------------------------- #


class ModelRef(_WireModel):
    provider_id: str = ""
    model_id: str = ""
    variant: str = ""


class AgentRef(_WireModel):
    id: str = ""
    mode: str = ""


class Session(_WireModel):
    """SPEC §4.2 (implemented shape: flattened token rollups,
    zero-value defaults, three mode fields)."""

    id: str
    workspace_id: str = ""
    parent_session_id: str = ""
    title: str = ""
    status: str = "idle"
    created_at: str = ""
    updated_at: str = ""
    message_count: int = 0
    model: ModelRef = Field(default_factory=ModelRef)
    agent: AgentRef = Field(default_factory=AgentRef)
    tokens_input: int = 0
    tokens_output: int = 0
    # None when no turn reported a real cost; 0.0 is a provider-confirmed free turn.
    cost_usd: float | None = None
    mode: str = "edit"  # P1.1 #1063: ``chat`` mode removed (unenforced == edit)
    edit_mode: str = "diff"
    archived: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# §4.4 / §4.5 — messages + parts
# --------------------------------------------------------------------------- #


class Part(_WireModel):
    """SPEC §4.5 — one flat struct, discriminated by ``type``.

    The backend serializes parts "omitempty" style: only fields the
    part actually set are on the wire, plus the always-kept identity
    triple (``id``/``type``/``agent_id``). Declared here are the
    fields common across the core part types; anything else (e.g.
    ``unified_diff`` on a ``file_diff``) is preserved via
    ``extra="allow"`` and reachable as an attribute.
    """

    id: str = ""
    type: str
    agent_id: str = ""
    text: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    # tool_call / tool_result
    call_id: str = ""
    tool_name: str = ""
    thought: str = ""
    input: dict[str, Any] = Field(default_factory=dict)
    content: list[Part] = Field(default_factory=list)
    is_error: bool = False
    cached: bool = False
    duration_ms: float = 0.0

    # MCP Apps 2026-01-26 public capability reference. Private result metadata
    # remains host-side and is intentionally absent from this wire model.
    app_instance_id: str = ""
    resource_uri: str = ""
    source_server: str = ""
    data_ref: str = ""
    mime_type: str = ""
    height: int = 0

    # artifact_review
    review_id: str = ""
    artifact_id: str = ""
    artifact_version: int = 0
    artifact_sha256: str = ""
    review_text: str = ""
    anchor: dict[str, Any] = Field(default_factory=dict)

    # routing_decision
    selected_agent: str = ""
    rationale: str = ""
    execution_path: str = ""

    # injection: harness data the agent was given. ``source`` names it; a compaction's
    # record is ``source="summarization"`` (``text`` = the summary the model got) with
    # ``trigger`` ("auto" | "manual") and ``compaction_id`` (pairs it with the
    # ``compaction.*`` events).
    source: str = ""
    trigger: str = ""
    compaction_id: str = ""
    # notice: a UI/provenance record the model was never told -- ``source`` (e.g.
    # "compaction_failed"), ``text`` (plain language), ``code`` (the typed error), plus
    # ``trigger`` / ``compaction_id`` for a failed compaction.
    code: str = ""

    # A stored ``compaction`` part (written before the summarization record replaced
    # it): read only. ``summary`` is its prose, ``auto`` a policy trigger,
    # ``compacted_message_ids`` the rows it stood in for.
    summary: str = ""
    auto: bool = False
    compacted_message_ids: list[str] = Field(default_factory=list)


class Tokens(_WireModel):
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0


class Message(_WireModel):
    """SPEC §4.4 + v0.2 ``error_info``."""

    id: str
    session_id: str = ""
    turn_id: str = ""
    role: str
    created_at: str = ""
    updated_at: str = ""
    parts: list[Part] = Field(default_factory=list)
    tokens: Tokens = Field(default_factory=Tokens)
    # None when the provider reported no cost for this message.
    cost_usd: float | None = None
    stop_reason: str = ""
    error_info: ErrorInfo | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def text(self) -> str:
        """All ``text`` part content joined in wire order."""

        return "\n".join(p.text for p in self.parts if p.type == "text" and p.text)


class PostMessageAck(_WireModel):
    """POST /v1/sessions/{sid}/messages ack (SPEC §6.3): the turn
    itself streams asynchronously over SSE."""

    message_id: str
    accepted_at: str = ""
    task_handle: str | None = None
    #: ``started`` (a turn began) or ``pending_steer`` (it joins the running turn).
    state: str = "started"
    idempotent_replay: bool = False


# --------------------------------------------------------------------------- #
# CLIO document artifacts
# --------------------------------------------------------------------------- #


class DocumentAnchor(_WireModel):
    """What one comment points at (the server's ``gact.documents.models.DocumentAnchor``).

    ``profile`` is ``text-quote``, ``pdf-quad``, ``region``, ``dom``, ``sheet-range``,
    ``slide-shape``, ``native-comment`` or ``source-map``. ``quoted_from`` says which text of
    the file a quote is of: ``source``, as it is written, or ``rendered``, as a page shows it.
    """

    profile: str
    exact: str = ""
    prefix: str = ""
    suffix: str = ""
    quoted_from: str | None = None
    source_path: str = ""
    start: int | None = None
    end: int | None = None
    page_index: int | None = None
    quads: list[list[float]] = Field(default_factory=list)
    selector: str = ""
    stable_id: str = ""
    sheet: str = ""
    cell_range: str = ""
    slide_id: str = ""
    shape_id: str = ""
    native_comment_id: str = ""
    rect: list[float] = Field(default_factory=list)
    natural_width: int | None = None
    natural_height: int | None = None
    crop_asset: str = ""
    tag: str = ""
    text_excerpt: str = ""
    html_excerpt: str = ""
    src: str = ""
    viewport_width: int | None = None
    source: dict[str, Any] = Field(default_factory=dict)


class ArtifactReview(_WireModel):
    """A durable user-to-agent document review instruction."""

    id: str
    session_id: str
    workspace_id: str
    artifact_id: str
    artifact_name: str
    artifact_version: int
    artifact_sha256: str
    anchor: DocumentAnchor
    text: str
    status: str
    native: bool = False
    message_id: str = ""
    created_at: str = ""
    error: str = ""


class DocumentManifest(_WireModel):
    """Viewer and editor routing for an immutable document version."""

    artifact_id: str
    workspace_id: str
    name: str
    version: int
    sha256: str
    mime_type: str
    profile: str
    content_url: str
    anchors: list[str] = Field(default_factory=list)
    native_open: bool = False
    rendition_formats: list[str] = Field(default_factory=list)
    missing_characters: list[str] = Field(default_factory=list)
    missing_scripts: list[dict[str, Any]] = Field(default_factory=list)
    can_render_again: bool = False
    omitted: list[dict[str, Any]] = Field(default_factory=list)
    copy_source: str = ""
    made_from: str = ""
    not_carried_over: list[dict[str, Any]] = Field(default_factory=list)
    provenance: dict[str, Any] = Field(default_factory=dict)


class DocumentWorkingCopy(_WireModel):
    """A confined mutable file whose saves mint immutable revisions."""

    id: str
    session_id: str
    workspace_id: str
    artifact_name: str
    base_artifact_id: str
    head_artifact_id: str
    base_version: int
    head_version: int
    base_sha256: str
    last_sha256: str
    path: str
    writable: bool
    auto_checkpoint: bool
    status: str
    conflict_head_artifact_id: str = ""
    error: str = ""


# --------------------------------------------------------------------------- #
# §4.7 / §6.11 — permissions
# --------------------------------------------------------------------------- #


class PermissionToolCall(_WireModel):
    tool_name: str = ""
    input: dict[str, Any] = Field(default_factory=dict)


class PermissionRequest(_WireModel):
    """SPEC §4.7 — the thin implemented row. Resolution fields
    (``action``/``resolved_at``/``reason``/``policy``) appear only
    once the row leaves ``pending``."""

    id: str
    session_id: str = ""
    tool_call: PermissionToolCall = Field(default_factory=PermissionToolCall)
    summary: str = ""
    created_at: str = ""
    status: str = "pending"
    action: str = ""
    resolved_at: str = ""
    reason: str = ""


class PermissionList(_WireModel):
    """GET /v1/permissions — rows (desc by created_at) + list metadata."""

    permissions: list[PermissionRequest] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# ask-user / clarifying-question protocol (#333)
# --------------------------------------------------------------------------- #


class UserQuestionOption(_WireModel):
    """One selectable option on a ``choice``/``confirmation`` question."""

    label: str = ""
    value: str = ""
    description: str = ""
    recommended: bool = False


class UserQuestion(_WireModel):
    """An asynchronous Question, independent of whether its agent chooses to wait.

    Mirrors the server's ``clio_agent.gact.types.UserQuestion`` wire shape
    (only the client-relevant subset is declared; anything richer is
    preserved via ``extra="allow"``). Returned by
    ``GET /v1/sessions/{sid}/questions`` and the answer endpoint. While a
    question is pending, accepted work and model execution may continue.
    ``answer_input`` names the existing confirmed recipient-input record;
    the answer's creation turn alone does not identify its continuation.
    """

    id: str
    session_id: str = ""
    owner_session_id: str = ""
    attended_session_id: str = ""
    prompt: str = ""
    status: str = "pending"
    kind: str = "freeform"
    options: list[UserQuestionOption] = Field(default_factory=list)
    allow_freeform: bool = True
    created_at: str = ""
    updated_at: str = ""
    expires_at: str = ""
    source: str = "orchestrator"
    turn_id: str = ""
    attempt_id: str = ""
    answer: str = ""
    selected_options: list[str] = Field(default_factory=list)
    answer_metadata: dict[str, Any] = Field(default_factory=dict)
    answer_input: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# §6.5 — agent catalog
# --------------------------------------------------------------------------- #


class AgentInfo(_WireModel):
    """One row in ``GET /v1/agents`` (SPEC §6.5 + v0.2 §4.3.1).

    Mirrors the client-relevant subset of the server's ``AgentDef``:
    the display triple (``id``/``title``/``description``), the routing
    metadata the CLI's ``/experts`` and ``/registry`` render (``tier``/
    ``specialization``/``keywords``), and the curated surface lists.
    Anything richer on the wire (e.g. ``capability_refs``, ``module``,
    ``signature``) is preserved via ``extra="allow"``.

    The server sends the agent's name as ``name``, as the app reads it too; :attr:`title`
    is that name unless the row carries a title of its own.
    """

    id: str
    source: str = "builtin"
    name: str = ""
    title: str = ""
    description: str = ""
    parent_id: str = ""
    tier: int = 0
    specialization: str = ""
    keywords: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    enabled: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _title_from_name(self) -> AgentInfo:
        if not self.title:
            self.title = self.name
        return self


#: The name ``AgentInfo`` had through 0.9.7.1. ``clio.Agent`` is the SDK's agent class.
Agent = AgentInfo


# --------------------------------------------------------------------------- #
# §6.5 / §6.6 — unified tool catalog
# --------------------------------------------------------------------------- #


class Tool(_WireModel):
    """One row in the unified ``GET /v1/tools`` catalog (SPEC §6.5).

    Flattens every tool the bundled in-process gateway and any installed
    third-party MCP servers expose. ``server_id``/``source`` say where a
    tool comes from; error rows (a server that failed introspection) set
    ``source="error"`` and carry the reason in ``description`` — surfaced,
    never dropped (no silent fallback).
    """

    id: str = ""
    name: str = ""
    description: str = ""
    server_id: str = ""
    source: str = ""
    owner: str = ""
    tags: list[str] = Field(default_factory=list)
    visible_to: list[str] = Field(default_factory=list)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# §6.16 — /v1/metrics
# --------------------------------------------------------------------------- #


class MetricsSessions(_WireModel):
    total: int = 0
    active: int = 0
    by_status: dict[str, int] = Field(default_factory=dict)


class MetricsMessages(_WireModel):
    total: int = 0
    by_role: dict[str, int] = Field(default_factory=dict)


class MetricsTokens(_WireModel):
    input_total: int = 0
    output_total: int = 0
    cache_read_total: int = 0
    cache_write_total: int = 0


class MetricsCost(_WireModel):
    total_usd: float = 0.0
    by_provider: dict[str, float] = Field(default_factory=dict)


class MetricsLatencyStat(_WireModel):
    count: int = 0
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    max_ms: float = 0.0


class Metrics(_WireModel):
    """GET /v1/metrics body — SPEC §6.16. Aggregate runtime counters."""

    uptime_s: int = 0
    sessions: MetricsSessions = Field(default_factory=MetricsSessions)
    messages: MetricsMessages = Field(default_factory=MetricsMessages)
    tokens: MetricsTokens = Field(default_factory=MetricsTokens)
    cost: MetricsCost = Field(default_factory=MetricsCost)
    latencies: dict[str, MetricsLatencyStat] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# §6 — /v1/providers/lm (LM config)
# --------------------------------------------------------------------------- #


class LMProviderPreset(_WireModel):
    """One row in the provider picker (subset of the server's shape)."""

    id: str = ""
    provider_id: str = ""
    label: str = ""
    provider: str = ""
    litellm_prefix: str = ""
    api_base: str = ""
    suggested_model: str = ""
    requires_api_key: bool = True
    auth_method: str = "api_key"
    is_authenticated: bool = False
    description: str = ""
    status: str = "unknown"
    status_message: str = ""
    configuration_fields: list[dict[str, Any]] = Field(default_factory=list)
    supports_runtime_sizing: bool = False
    managed_service_id: str = ""


class LMProvider(_WireModel):
    """GET /v1/providers/lm body (server type ``LMProviderInfo``).

    Reports the live LM config the CLI's ``/models`` renders: whether an
    agent is wired (``configured``), the bound provider/model/endpoint,
    the sampling + context budget, and the enumerated ``presets`` the
    picker offers. ``api_key`` is never on the wire.
    """

    configured: bool = False
    provider_id: str = ""
    provider: str = ""
    api_base: str = ""
    model: str = ""
    temperature: float | None = None
    max_tokens: int = 0
    context_length: int = 0
    chosen_context: int | None = None
    context_window: int | None = None
    is_reasoning: bool = False
    native_tool_calling: bool = False
    thinking_budget: int = 0
    transport: str | None = None
    state: str = "idle"
    status_message: str = ""
    error: str = ""
    operation_id: str = ""
    provider_options: dict[str, str] = Field(default_factory=dict)
    presets: list[LMProviderPreset] = Field(default_factory=list)
