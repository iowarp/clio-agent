"""GACT v0.2 wire types as Pydantic models.

Shapes mirror ``gact-tui/contract/SPEC.md`` (v0.2). This module is the Python
counterpart of the Go types at ``gact-tui/emulator/pkg/gact/``; field names + JSON
keys match so generated client code rounds-trips cleanly. Only the shapes we
actually emit or consume live here — we stub incrementally as each endpoint lands.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from clio_agent.arc.schema import SegmentKind
from clio_agent.gact.context_frame_types import ContextFrame as ContextFrame
from clio_agent.gact.context_frame_types import ContextFrameItem as ContextFrameItem
from clio_agent.gact.context_preferences_types import (
    ContextPreferences as ContextPreferences,
)
from clio_agent.gact.context_preferences_types import (
    UpdateContextPreferencesRequest as UpdateContextPreferencesRequest,
)
from clio_agent.gact.interaction_types import (
    AnswerUserQuestionRequest as AnswerUserQuestionRequest,
)
from clio_agent.gact.interaction_types import (
    CreateUserQuestionRequest as CreateUserQuestionRequest,
)
from clio_agent.gact.interaction_types import PendingInteraction as PendingInteraction
from clio_agent.gact.interaction_types import (
    PendingInteractionSource as PendingInteractionSource,
)
from clio_agent.gact.interaction_types import (
    RespondInteractionRequest as RespondInteractionRequest,
)
from clio_agent.gact.interaction_types import UserQuestion as UserQuestion
from clio_agent.gact.interaction_types import UserQuestionOption as UserQuestionOption
from clio_agent.gact.lm_provider_types import (
    LMProviderConfigurationField as LMProviderConfigurationField,
)
from clio_agent.gact.lm_provider_types import LMProviderInfo as LMProviderInfo
from clio_agent.gact.lm_provider_types import LMProviderPreset as LMProviderPreset
from clio_agent.gact.lm_provider_types import LMProviderRequest as LMProviderRequest
from clio_agent.gact.parts import CapabilityFlags, Part
from clio_agent.gact.run_request import RunRequestFields
from clio_agent.gact.workspace_types import (
    CreateWorkspaceRequest as CreateWorkspaceRequest,
)
from clio_agent.gact.workspace_types import (
    ListWorkspacesResponse as ListWorkspacesResponse,
)
from clio_agent.gact.workspace_types import (
    Workspace as Workspace,
)

# ---------------------------------------------------------------------------
# §3 — health + capabilities
# ---------------------------------------------------------------------------


class IntegrationProgressComponent(BaseModel):
    """One component inside ``IntegrationProgress.components``."""

    status: Literal["pending", "preparing", "ready", "skipped"]
    label: str
    detail: Optional[str] = None
    updated_at: Optional[float] = None


class IntegrationProgress(BaseModel):
    """Background preparation progress for ``managed_packages`` while preparing."""

    phase: Optional[str] = None
    completed_count: Optional[int] = None
    total_count: Optional[int] = None
    components: Optional[dict[str, IntegrationProgressComponent]] = None
    started_at: Optional[float] = None


class Integration(BaseModel):
    """One subsystem row in ``/v1/health.integrations[]`` (v0.2 §3.4).

    ``name``/``status``/``detail`` are the v0.2 back-compat triple. The richer optional
    fields (#800) carry the :class:`clio_agent.runtime.status.IntegrationStatus` detail so
    the single doctor engine loses nothing on the wire. ``summary`` is one plain sentence
    saying what the row means for the person and ``next_action`` the step they take
    ("No action required." when none), both defined once per row in
    :mod:`clio_agent.runtime.health_wording`. ``detail`` is the probe's own technical text
    (mechanism, ports, counts, and any engineer note), for a folded technical view.
    """

    name: str
    status: Literal["ready", "degraded", "unavailable"]
    detail: str = ""
    summary: Optional[str] = None
    config_source: Optional[str] = None
    next_action: Optional[str] = None
    endpoint: Optional[str] = None
    required: bool = True
    reason: Optional[str] = None  # typed row reason, e.g. clio_core_starting (additive)
    # Sandbox row only (None elsewhere): whether agent tools are OS-fenced now, whether the
    # user must acknowledge running without a fence, and the banner text when they must.
    active: Optional[bool] = None
    acknowledgement_required: Optional[bool] = None
    warning: Optional[str] = None
    # managed_packages row only, while background preparation is running (None elsewhere).
    progress: Optional[IntegrationProgress] = None


class HealthResponse(BaseModel):
    """GET /v1/health — SPEC §3.4 with v0.2 integration_health additions."""

    healthy: bool
    uptime_s: int
    overall_status: Optional[Literal["ready", "degraded", "unavailable"]] = None
    integrations: Optional[list[Integration]] = None
    # #772: whether the tool-runtime hooks (permission gate + tool observer) are installed.
    # ``False``: the install *failed* and tools would run ungated/unobserved, the worst silent
    # fallback, surfaced (``app.state.tool_hooks_install_error``, logged as
    # ``reason=tool_runtime_hooks_install_failed``). ``None``: not determined yet, deferred
    # agent init has not installed the hooks (or the agent failed: ``agent_init_error``).
    tool_hooks_installed: Optional[bool] = None
    context_mode: Optional[Literal["clio_core", "history"]] = None  # history: no clio-core
    # When each startup step ran, in seconds since the process started (gact/boot_timing.py):
    # ``steps`` (finished), ``running`` and ``marks`` such as ``serving`` and ``agent_ready``.
    boot: Optional[dict[str, Any]] = None
    # ``starting`` until the startup row (task runtime, marketplace, agent) is up, then ``ready``
    # (gact/boot_timing.readiness); ``failed`` once the task runtime's start failed, until CLIO
    # restarts. ``starting`` lists what is still coming up; ``failure`` says why it failed.
    readiness: Optional[Literal["starting", "ready", "failed"]] = None
    starting: Optional[list[str]] = None
    failure: Optional[dict[str, str]] = None


class BackendInfo(BaseModel):
    name: str
    version: str
    vendor: str
    homepage: str = ""


class TransportFlags(BaseModel):
    events_sse: bool = True
    events_websocket: bool = False


class AuthInfo(BaseModel):
    schemes: list[str] = Field(default_factory=lambda: ["trust_socket"])
    current: str = "trust_socket"


class Extension(BaseModel):
    id: str
    version: str
    docs: str = ""


class MarketplaceVersion(BaseModel):
    """The default marketplace's registry pin (mirrors a source-ledger row, #A5)."""

    source: str
    ref: str
    pinned_commit: str
    installed_commit: str
    source_id: str


class VersionInfo(BaseModel):
    """``versions`` on ``GET /v1/capabilities`` (desktop Versions panel, #A5).

    Built best-effort by ``gact/version_info.py::build_version_info`` — an
    unresolvable field types as ``"unknown"``, never raises.
    """

    clio_agent: str
    backend_build: str
    python: str
    gact_contract: str
    marketplace: Optional[MarketplaceVersion] = None


class Capabilities(BaseModel):
    """GET /v1/capabilities — SPEC §3.3."""

    contract_version: str = "0.2"
    backend: BackendInfo
    capabilities: CapabilityFlags
    transports: TransportFlags = Field(default_factory=TransportFlags)
    auth: AuthInfo = Field(default_factory=AuthInfo)
    extensions: list[Extension] = Field(default_factory=list)
    versions: Optional[VersionInfo] = None  # additive (#A5)


# ---------------------------------------------------------------------------
# §14 — error taxonomy (v0.2)
# ---------------------------------------------------------------------------


class ErrorInfo(BaseModel):
    """Structured error envelope — SPEC §14.

    Carried as the body of HTTP 4xx/5xx responses (wrapped in
    ``{"error": ErrorInfo}``) and on ``Message.error_info`` for
    turn-level errors.
    """

    error: str  # machine-readable taxonomy tag
    message: str  # user-facing description
    details: dict[str, Any] = Field(default_factory=dict)
    recoverable: bool = False
    retry_after_s: Optional[int] = None


class ErrorEnvelope(BaseModel):
    """SPEC §6.0 wrapper. v0.1 had ``{error: {code, message, details}}``;
    v0.2 carries an ``ErrorInfo`` inside the same wrapper so v0.1
    clients keep deserialising the outer ``error`` object — the
    inner shape just gains fields."""

    error: ErrorInfo


# ---------------------------------------------------------------------------
# §6.19 — memory stats (v0.2)
# ---------------------------------------------------------------------------


class CacheStats(BaseModel):
    """ARC cache counters — SPEC §6.19."""

    hits: int = 0
    misses: int = 0
    hit_rate: float = 0.0  # [0..1]
    capacity: int = 0


class SessionMemoryStats(BaseModel):
    """Per-session context retention — SPEC §6.19. Populated only
    when ?session_id= is supplied."""

    session_id: str
    messages_retained: int = 0
    tokens_retained: int = 0
    tokens_budget: Optional[int] = None  # null = unbounded
    profiles_attached: int = 0
    context_files_attached: int = 0
    context_files_by_mode: dict[str, int] = Field(default_factory=dict)
    compact_summaries: int = 0
    token_pressure: float = 0.0
    threshold_state: Literal["empty", "normal", "warning", "critical"] = "empty"
    compaction_recommended: bool = False


class SessionContextPolicy(BaseModel):
    """Effective context and memory policy for one session.

    This is intentionally separate from ``Session.metadata`` so clients can
    discover CLIO's current memory compartment semantics without reverse
    engineering ad-hoc metadata keys.
    """

    session_id: str
    memory_scope: Literal["session"] = "session"
    writable_scope: Literal["session"] = "session"
    cross_session_read_available: bool = False
    cross_session_read_endpoint: Optional[str] = None
    requires_user_consent: bool = True
    notes: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ContextStateResponse(BaseModel):
    """GET /v1/sessions/{sid}/context/state — the ARC live context plane for a scope.

    Two token readings, both model-window-relative (``window_tokens`` from the model's
    resolved context window):

    * ``live_tokens`` / ``pct_used`` — the **segment-store attribution** (sum of
      per-segment ``token_count`` over the live render). This is what the editable
      blocks (``categories`` below, mutated via ``/context/ops``) add up to.
    * ``used_tokens`` / ``used_pct`` — the **model-grounded** reading: the LAST LM call's
      real prompt tokens (provider ``prompt_tokens`` → ``litellm.token_counter`` fallback,
      the same source the in-turn auto-compactor uses). ``null`` between turns / when
      unknown. This is the true "how full is the window" number for the active expert.

    ``autocompact_pct`` is the fraction at which auto-compaction triggers (so a UI can draw
    the line). ``categories`` buckets ``tokens_by_kind`` into Claude-Code-``/context``-style
    groups, plus a ``framing`` entry = ``used_tokens − live_tokens`` (the system-prompt +
    tool-schema overhead the model sees but ARC does not store/edit), when both are known.
    ``prompt_breakdown`` separately attributes the actual last request's system
    sections, tool definitions, skills and messages using explicit text estimates.
    These estimates never replace the provider total or pretend to price media.
    """

    session_id: str
    scope: str
    as_of: Optional[int] = None
    window_tokens: int = 0
    live_tokens: int = 0
    pct_used: Optional[float] = None
    used_tokens: Optional[int] = None
    used_pct: Optional[float] = None
    used_tokens_source: Optional[Literal["provider", "estimated"]] = None
    usage_model: Optional[str] = None
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_tokens_measured: bool = False
    autocompact_enabled: bool = True
    autocompact_pct: Optional[float] = None
    live_block_count: int = 0
    tokens_by_kind: dict[str, int] = Field(default_factory=dict)
    categories: dict[str, int] = Field(default_factory=dict)
    prompt_breakdown: dict[str, Any] | None = None
    usage_recorded_at: str | None = None
    segments: list[dict[str, Any]] = Field(default_factory=list)
    render_text: str = ""
    messages: list[dict[str, Any]] = Field(default_factory=list)


class ContextOpRequest(BaseModel):
    """POST /v1/sessions/{sid}/context/ops — apply one live-context operation.

    Only the fields relevant to ``op`` are used (append/insert: ``kind`` +
    ``content`` [+ ``position`` for insert]; delete: ``ids``; summarize: ``ids`` +
    ``summary_content``).
    """

    op: Literal["append", "insert", "delete", "summarize"]
    scope: str
    kind: Optional[SegmentKind] = None
    content: Optional[dict[str, Any]] = None
    position: Optional[int] = None
    ids: Optional[list[str]] = None
    summary_content: Optional[dict[str, Any]] = None
    step: int = -1
    token_count: int = 0
    trace_ref: str = ""


class ContextOpResponse(BaseModel):
    """Result of a context op plus a fresh state snapshot so the TUI updates without a 2nd GET."""

    session_id: str
    scope: str
    op: str
    applied: bool = True
    result: Optional[dict[str, Any]] = None
    tombstoned_count: Optional[int] = None
    live_block_count: int = 0
    tokens_by_kind: dict[str, int] = Field(default_factory=dict)
    pct_used: Optional[float] = None


class ContextSearchHit(BaseModel):
    """One ranked scope from a context discovery search."""

    scope: str
    score: float


class ContextSearchResponse(BaseModel):
    """GET /v1/sessions/{sid}/context/search — semantic discovery over scopes.

    ``semantic`` is True only for real BM25 (clio-core, indexer chimod composed);
    False covers both LocalFS's deliberate naive fallback (reason "") and a
    clio-core backend missing the indexer (#905, ``semantic_unavailable_reason``
    set) — never silently claimed True when it isn't real.
    """

    session_id: str
    query: str
    semantic: bool = False
    semantic_unavailable_reason: str = ""
    hits: list[ContextSearchHit] = Field(default_factory=list)


class GlobalMemoryStats(BaseModel):
    """ARC-wide totals — SPEC §6.19."""

    conversations_total: int = 0
    invocations_total: int = 0


class MemoryStats(BaseModel):
    """GET /v1/memory/stats body — SPEC §6.19.

    ``global`` is a Python keyword, so the attribute is spelled
    ``global_``; ``serialization_alias`` maps it to the wire key
    ``global``. FastAPI's response-rendering path uses the alias
    automatically when ``response_model_by_alias=True`` on the
    route (set in app.py).
    """

    cache: CacheStats
    session: Optional[SessionMemoryStats] = None
    global_: GlobalMemoryStats = Field(
        default_factory=GlobalMemoryStats,
        alias="global",
        serialization_alias="global",
    )
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class SessionRecallHit(BaseModel):
    """One transcript-memory match.

    This is intentionally provenance-heavy so a future orchestrator or TUI can
    show where cross-session memory came from before using it as context.
    """

    session_id: str
    session_title: str = ""
    workspace_id: str = ""
    message_id: str
    part_id: str = ""
    role: Literal["user", "assistant", "system", "tool"]
    created_at: str
    updated_at: str = ""
    text: str
    score: float = 0.0
    match_terms: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SessionRecallResponse(BaseModel):
    """GET /v1/session-recall/search response."""

    query: str
    include_cross_session: bool = False
    searched_sessions: list[str] = Field(default_factory=list)
    hits: list[SessionRecallHit] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# §4 — data model (populated incrementally)
# ---------------------------------------------------------------------------


class ModelRef(BaseModel):
    """Per-session or per-message model selection reference."""

    provider_id: str = ""
    model_id: str = ""
    variant: str = ""


class AgentRef(BaseModel):
    """Per-session agent selection: an installed agent (``id`` or ``marketplace/id``)."""

    id: str = Field(min_length=1)
    mode: str = ""


class Session(BaseModel):
    """GACT v0.2 §4.2. Fields CLIO doesn't populate yet are absent
    on the wire rather than carrying nulls — see SPEC §3.2 on
    clients tolerating missing-optional fields."""

    id: str
    workspace_id: str
    title: str
    status: Literal[
        "idle",
        "running",
        "stopping",
        "waiting_permission",
        "waiting_user",
        "error",
        "cancelled",
    ] = "idle"
    created_at: str
    updated_at: str
    last_interaction_at: str = ""
    message_count: int = 0
    parent_session_id: str = ""
    model: ModelRef = Field(default_factory=ModelRef)
    agent: AgentRef = Field(default_factory=lambda: AgentRef(id="main"))  # as the store
    tokens_input: int = 0
    tokens_output: int = 0
    cost_usd: Optional[float] = None  # null when SessionRecord.cost_known is False
    # capabilities.plan_mode + edit_modes. P1.1 #1063 deleted the unenforced ``chat`` mode (== edit).
    mode: Literal["plan", "edit", "architect"] = "edit"
    edit_mode: Literal["diff", "whole", "patch"] = "diff"
    routing_mode: Literal["auto", "chat", "experts", "reasoning_only"] = "auto"
    # iowarp/clio-agent #1034 — approval axis, ORTHOGONAL to ``mode`` (default
    # "ask"). Decides a non-read call at the gate's prompt boundary; the
    # plan/architect lock + reads-never-gated invariant sit ABOVE it (gate docs).
    approval_mode: Literal["ask", "auto-edits", "bypass", "ai-review", "spotter-ai"] = "ask"
    metadata: dict[str, Any] = Field(default_factory=dict)
    # iowarp/gact-tui §audit/E-14: lets the desktop and TUI archive a
    # session for "hide from the active list, keep around for browse".
    # Default false so existing sessions stay visible.
    archived: bool = False


class CreateSessionRequest(RunRequestFields):
    """POST /v1/sessions body — SPEC §6.2 plus the run fields (``gact/run_request.py``)."""

    workspace_id: str = "ws_default"
    title: str = ""
    model: Optional[ModelRef] = None
    agent: Optional[AgentRef] = None
    mode: Literal["plan", "edit", "architect"] = "edit"  # P1.1 #1063: no ``chat`` (422 rejects it)
    edit_mode: Literal["diff", "whole", "patch"] = "diff"
    routing_mode: Literal["auto", "chat", "experts", "reasoning_only"] = "auto"
    approval_mode: Literal["ask", "auto-edits", "bypass", "ai-review", "spotter-ai"] = "ask"
    metadata: dict[str, Any] = Field(default_factory=dict)


class UpdateSessionRequest(BaseModel):
    """PATCH /v1/sessions/{sid} body — only the fields the TUI lets
    the user toggle live. Everything is optional; missing fields
    leave the corresponding session attribute alone."""

    title: Optional[str] = None
    model: Optional[ModelRef] = None
    agent: Optional[AgentRef] = None
    mode: Optional[Literal["plan", "edit", "architect"]] = None  # P1.1 #1063: no ``chat``
    edit_mode: Optional[Literal["diff", "whole", "patch"]] = None
    # routing_mode: the planner override (auto/chat/experts/reasoning_only).
    routing_mode: Optional[Literal["auto", "chat", "experts", "reasoning_only"]] = None
    approval_mode: Optional[Literal["ask", "auto-edits", "bypass", "ai-review", "spotter-ai"]] = (
        None  # #1034
    )
    # iowarp/gact-tui §audit/E-14: the desktop needs to push pin state
    # (`metadata.pinned: bool`) and archive state. Without these the
    # desktop's controls flip the UI optimistically but the changes are
    # lost on the next refresh.
    metadata: Optional[dict[str, Any]] = None
    archived: Optional[bool] = None


class MoveSessionRequest(BaseModel):
    """POST /v1/sessions/{sid}/move body: the workspace the conversation moves to."""

    workspace_id: str = Field(min_length=1)


class ListSessionsResponse(BaseModel):
    """GET /v1/sessions body.

    ``next_cursor`` and ``total`` are set on a paged request (``limit`` or
    ``cursor`` given); an unpaged request returns every row and leaves them unset.
    """

    sessions: list[Session]
    next_cursor: Optional[str] = None
    total: Optional[int] = None


# ---------------------------------------------------------------------------
# §4.4 — Message + Part (subset populated by BBB9)
# ---------------------------------------------------------------------------


class ContextFile(BaseModel):
    """SPEC §6.9 — a file pinned into a session's context."""

    path: str
    mode: Literal["edit", "read", "pin"] = "read"
    added_at: str
    last_modified: str = ""
    size: int = 0
    language: str = ""


class Tokens(BaseModel):
    """Per-message token counts — SPEC §4.4."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0


class Message(BaseModel):
    """SPEC §4.4 + v0.2 error_info. Fields outside BBB9's scope
    (model/tokens/cost/stop_reason/parent etc.) default to zero /
    empty until their endpoints land."""

    id: str
    session_id: str
    # turn_id correlates this message with its user-turn (#711): the agent-lifecycle
    # id that equals the originating user message id. For a user message it equals
    # its own ``id``; for the assistant/system reply it equals the user message id
    # that started the turn. Durable (persisted in the ledger + GET /messages) and
    # the same value carried by ``semantic.event`` payloads, so consumers join the
    # assistant prose stream to the execution trajectory without heuristics. Empty
    # only for messages created outside any active turn.
    turn_id: str = ""
    role: Literal["user", "assistant", "system", "tool"]
    created_at: str
    updated_at: str
    parts: list[Part] = Field(default_factory=list)
    tokens: Tokens = Field(default_factory=Tokens)
    cost_usd: Optional[float] = None  # None = not reported, never a fabricated 0.0
    stop_reason: str = ""
    error_info: Optional[ErrorInfo] = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_wire(self) -> dict[str, Any]:
        """Project this message to its on-the-wire dict with slimmed parts.

        The message envelope (tokens/cost/stop_reason/metadata) keeps its
        ``exclude_none`` shape so existing readers see the same top-level keys;
        only the nested ``parts`` are projected through :meth:`Part.to_wire` so
        they drop their unused per-type fields.
        """

        wire = self.model_dump(exclude_none=True)
        wire["parts"] = [part.to_wire() for part in self.parts]
        return wire


# The message submission/acceptance contract (``MessageBehavior``,
# ``PostMessageRequest``, ``PostMessageResponse``) is OWNED by
# ``gact.message_contract`` and re-exported here so every existing
# ``from clio_agent.gact.types import PostMessageRequest`` keeps resolving to
# the one definition. The import sits mid-module (after ``AgentRef`` /
# ``ModelRef`` / ``Part`` are bound) because the contract module imports those
# three back out of this one.
from clio_agent.gact.message_contract import (  # noqa: E402, I001
    MessageBehavior as MessageBehavior,
    PostMessageRequest as PostMessageRequest,
    PostMessageResponse as PostMessageResponse,
)


class AgentCapabilityRef(BaseModel):
    """Normalized agent-visible capability.

    ``tools`` remains as the compact legacy list for existing clients. This
    richer shape lets a TUI distinguish tools, skills, and slash commands
    without scraping metadata or guessing from names.
    """

    kind: Literal["tool", "skill", "command"]
    id: str
    title: str = ""
    description: str = ""
    source: str = "builtin"
    status: Literal["available", "unavailable", "unknown"] = "available"
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentDef(BaseModel):
    """GACT §6.5 + v0.2 §4.3.1 multi-tier additions.

    The executable view of a resolved plugin agent (``resolution_agent_def``), with
    prompt/provider/model explicit so the turn engine reads them directly.
    """

    id: str
    #: plugin agent or subagent; ``skill`` command shim; ``builtin`` internal describer.
    source: Literal["plugin", "skill", "builtin"] = "builtin"
    title: str
    description: str = ""
    parent_id: str = ""
    system_prompt: str = ""
    prompt_id: str = ""
    prompt_profile: str = ""
    default_provider: str = ""
    default_model: str = ""
    # Per-expert provider identity (#818): data only, never secrets; empty inherits the default.
    api_base: str = ""  # explicit endpoint override for this expert's provider
    credential_ref: str = ""  # KEY into a credential source (e.g. "openai:acctB"), never a secret
    transport: str = ""  # transport hint: Codex (websocket/sse) or Claude Code (sdk)
    parameters: dict[str, Any] = Field(default_factory=dict)
    module: dict[str, Any] = Field(default_factory=dict)
    signature: dict[str, Any] = Field(default_factory=dict)
    structured_outputs: dict[str, Any] = Field(default_factory=dict)
    fanout: dict[str, Any] = Field(default_factory=dict)
    tools: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    capability_refs: list[AgentCapabilityRef] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    validation_errors: list[str] = Field(default_factory=list)

    # v0.2 — multi-tier routing
    tier: int = 0  # 0 = untagged, 1 = orchestrator, 2 = specialist, 3 = nanoagent
    specialization: str = ""
    keywords: list[str] = Field(default_factory=list)


class ListAgentsResponse(BaseModel):
    """GET /v1/agents body."""

    agents: list[AgentDef]


#: A tool's server-declared functional grouping (#1350 desktop Tools view), never
#: guessed from the tool NAME. Declared once at construction (``tool_instrumentation.
#: native_tool`` / ``boundary_observed_tool``, or a static gateway ``ToolCatalogEntry``).
ToolDomain = Literal[
    "workspace",
    "shell",
    "artifacts",
    "planning",
    "tasks",
    "schedules",
    "autonomy",
    "goals",
    "alerts",
    "resources",
    "surfaces",
    "providers",
    "memory",
    "agents",
    "workflows",
    "skills",
    "messaging",
    "interaction",
    "science",
    "browser",
    "web",
]


class Tool(BaseModel):
    """SPEC §4.6 (subset). The gateway surfaces a curated set per
    expert; we flatten them into a single catalog for GET
    /v1/catalog/tools."""

    id: str
    source: Literal["builtin", "mcp", "recipe", "extension"] = "builtin"
    server_id: Optional[str] = None
    name: str
    title: str = ""
    description: str = ""
    owner: str = ""
    tags: list[str] = Field(default_factory=list)
    visible_to: list[str] = Field(default_factory=list)
    # #1350: typed inputs/outputs + domain grouping for the desktop Tools view.
    # Additive-only on the wire (default {} / None), so existing clients that
    # never read these fields see no shape change.
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    domain: Optional[ToolDomain] = None


class ListToolsResponse(BaseModel):
    """GET /v1/catalog/tools body."""

    tools: list[Tool]


class RetryTurnRequest(BaseModel):
    notes: str = ""
    execute: bool = False
    model: Optional[ModelRef] = None
    provider_id: str = ""
    model_id: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class TurnAttempt(BaseModel):
    id: str
    session_id: str
    source_message_id: str
    status: Literal["recorded", "queued", "running", "completed", "failed", "cancelled"] = (
        "recorded"
    )
    created_at: str
    updated_at: str
    notes: str = ""
    model: ModelRef = Field(default_factory=ModelRef)
    warning: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# §6.16 — /v1/metrics
# ---------------------------------------------------------------------------


class MetricsSessions(BaseModel):
    total: int = 0
    active: int = 0
    by_status: dict[str, int] = Field(default_factory=dict)


class MetricsMessages(BaseModel):
    total: int = 0  # every session's persisted message_count
    by_role: dict[str, int] = Field(default_factory=dict)  # recorded since this server started


class MetricsTokens(BaseModel):
    input_total: int = 0
    output_total: int = 0
    cache_read_total: int = 0
    cache_write_total: int = 0


class MetricsCost(BaseModel):
    total_usd: float = 0.0
    by_provider: dict[str, float] = Field(default_factory=dict)


class MetricsLatencyStat(BaseModel):
    count: int = 0
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    max_ms: float = 0.0


class Metrics(BaseModel):
    """GET /v1/metrics body — SPEC §6.16."""

    uptime_s: int
    sessions: MetricsSessions = Field(default_factory=MetricsSessions)
    messages: MetricsMessages = Field(default_factory=MetricsMessages)
    tokens: MetricsTokens = Field(default_factory=MetricsTokens)
    cost: MetricsCost = Field(default_factory=MetricsCost)
    latencies: dict[str, MetricsLatencyStat] = Field(default_factory=dict)
