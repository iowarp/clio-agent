"""GACT part grammar models.

This module owns the models that define GACT part payloads and their advertised
capabilities. ``clio_agent.gact.types`` re-exports these names for compatibility.

Attributes:
    CapabilityFlags: Flags describing the supported GACT part and API features.
    Part: The omnibus discriminated model for a GACT message part.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import Field

from clio_agent.gact.document_fields import (
    DocumentCapabilityFields,
    DocumentPartFields,
)


class CapabilityFlags(DocumentCapabilityFields):
    """SPEC §3.3 + v0.2 additions.

    We only claim capabilities we actually implement. Advertising a
    flag = ``True`` that isn't wired lies to the TUI; flip to
    ``True`` only once the underlying surface works.
    """

    # v0.1 baseline
    workspaces: bool = False
    sessions: bool = False
    subagents: bool = False
    mcp: bool = False
    lsp: bool = False
    files: bool = False
    diffs: bool = False
    permissions: bool = False
    providers: bool = False
    commands: bool = False
    voice: bool = False
    scheduled_sessions: bool = False
    hooks: bool = False
    session_tasks: bool = False
    metrics: bool = False
    session_branching: bool = False
    session_sharing: bool = False
    session_export: bool = False
    session_summary: bool = (
        False  # POST /sessions/{id}/summarize - user-facing TLDR (distinct from compact)
    )
    attachments_upload: bool = False  # POST /sessions/{id}/attachments - base64 byte upload
    multimodal_image_parts: bool = False  # POST /messages accepts/preserves image parts
    cost_tracking: bool = False
    thinking_blocks: bool = False
    edit_modes: bool = False
    plan_mode: bool = False
    search_messages: bool = False
    agent_write: bool = False
    skills_extraction: bool = False

    # v0.2 additions — SPEC §3.2.1
    agent_routing: bool = False
    memory: bool = False
    structured_errors: bool = False
    integration_health: bool = False
    tool_telemetry: bool = False

    # CLIO vendor truth flags. GACT conformance treats x_* keys as
    # vendor metadata, so these can carry richer values than booleans.
    x_clio_cancellation: Literal["none", "best_effort", "hard"] = "none"
    x_clio_executor_cancellation: bool = False
    x_clio_text_streaming: Literal["none", "batch", "best_effort_live"] = "none"
    x_clio_synthetic_posthoc_streaming: bool = False
    x_clio_stream_fallback_reasons: dict[str, dict[str, Any]] = Field(default_factory=dict)
    x_clio_direct_delete_permissions: bool = False
    x_clio_prompt_registry: bool = False
    x_clio_agent_plugins: bool = False
    x_clio_extension_library: bool = False
    x_clio_user_questions: bool = False
    x_clio_interactions: bool = False
    x_clio_retry_attempts: bool = False
    x_clio_context_frames: bool = False
    x_clio_semantic_events: bool = False
    x_clio_context_references: dict[str, Any] = Field(default_factory=dict)
    # #966 S2 / #968 — the /v1/artifacts read surface + user-pin channel, the
    # artifact.* SSE family, and resource_link parts carrying artifact:// wire ids.
    x_clio_artifacts: bool = False
    x_clio_child_activity_projection: dict[str, Any] = Field(default_factory=dict)
    x_clio_semantic_trace_backend: str = ""
    x_clio_semantic_trace_detail: str = ""
    x_clio_hook_backend: str = ""
    x_clio_hook_events: dict[str, Any] = Field(default_factory=dict)
    x_clio_capability_gaps: dict[str, dict[str, Any]] = Field(default_factory=dict)
    x_clio_task_record_store: dict[str, Any] = Field(default_factory=dict)
    # Composer lanes: explicit start-or-steer delivery on POST, the durable
    # pending-steer identity, the idle-promoted queue, and the immutable
    # workspace resource service (limits + converter inventory).
    x_clio_message_delivery: bool = False
    x_clio_pending_steers: bool = False
    x_clio_queued_messages: bool = False
    # GET /v1/workspaces/{wid}/h5grove/* for the HDF5 file viewer.
    x_clio_hdf5_viewer: bool = False
    # POST /v1/sessions/{sid}/move: re-home a conversation in another workspace.
    x_clio_session_move: bool = False
    x_clio_resources: dict[str, Any] = Field(default_factory=dict)


class Part(DocumentPartFields):
    """SPEC §4.5. The discriminator is ``type``; fields are
    ``omitempty`` JSON-wise so unused ones don't serialise.

    ``id`` is optional on the wire because v0.1 clients may omit it
    when POSTing user parts (they let the server assign an id). The
    server always populates it before emitting on SSE, so readers
    still see a stable id.
    """

    id: str = ""
    type: str
    metadata: dict[str, Any] = Field(default_factory=dict)

    # Per-part expert attribution (CLIO extension). Lets a client attribute every
    # turn/part to its source without parsing prose or inferring from metadata.
    agent_id: str = ""
    """The expert/agent that GENERATED this part (e.g. 'geospatial'), so a client
    can attribute every turn/part to its source without inference. Empty for
    user-authored parts."""

    # Monotonic arrival/wire order key within a turn (#731). Assigned when the
    # persisted assistant message is assembled so a reloaded conversation can be
    # restored to the exact order it streamed — even if a client re-sorts the
    # parts list. 1-based; ``0`` means "unsequenced" (a live part, ordered by the
    # SSE event id instead). Force-kept on the wire only when set (>0).
    sequence: int = 0

    # text / error (v0.1 error part shape)
    text: str = ""

    # image (CLIO extension for multimodal user content). A client may send
    # data or url; the server preserves the fields on the transcript and
    # validates provider support before scheduling the turn.
    data: Optional[str] = None
    url: Optional[str] = None
    media_type: Optional[str] = None

    # resource_ref — an immutable workspace resource reference. The resource
    # service owns the bytes and their revisions; a message carries only this
    # authorization-scoped handle plus the client's delivery preference, so the
    # transcript never inlines attachment bytes. ``name`` is shared with
    # ``resource_link`` below.
    resource_id: str = ""
    resource_revision: str = ""
    delivery_preference: str = ""

    # summon -- the person named what handles this message (``target_kind`` ``subagent``,
    # ``workflow``, ``flow`` or ``server``; ``target`` its name). The server acts only on these parts, never on an
    # ``@`` the person typed without picking it.
    target_kind: str = ""
    target: str = ""

    # context_ref -- a server-resolved reference to existing context in this
    # session's workspace. ``id`` remains the message-part identity; ``ref_id``
    # is the referenced repository identity. Labels are display-only and are
    # replaced with the authoritative repository label during admission.
    ref_kind: str = ""
    ref_id: str = ""
    label: str = ""
    revision: str = ""

    # routing_decision (v0.2 §4.5)
    selected_agent: str = ""
    rationale: str = ""
    confidence: float = 0.0
    heuristic: bool = False
    # iowarp/clio-agent#25: which path the selected expert actually
    # ran on. "fast" = deterministic tool template (no LM); "expert_
    # loop" = full DSPy ReAct iteration with the expert's tool set.
    # Empty when not applicable (e.g. chat path, or branches that
    # haven't been migrated to the classifier yet — analysis /
    # visualization will follow in their own issues). Field values
    # are user-neutral per CLAUDE.md Rule 3 (no DSPy terms in user-
    # facing payload).
    execution_path: str = ""

    # expert_handoff (CLIO extension). Typed mirror of the delegation row; client reads fields,
    # not ``text``. ``parent_agent`` delegated to ``child_agent``; ``stage`` = lifecycle phase
    # (``parent.resumed`` = orchestrator return twin), outcome reuses ``status``. ONE
    # ``delegate.started`` + ONE ``delegate.completed`` per delegation; a FAILURE concludes there
    # with ``status="failed"`` (#882), no dedup. #888: ``delegate.started`` + ``metadata`` carry
    # the typed ``workflow_state`` the parent PASSED INTO the child (only when non-empty, #885).
    parent_agent: str = ""
    child_agent: str = ""
    stage: str = ""

    # P2.10 (#1127): additive task/tool run-handle render contract. The same
    # fields appear for local and relay placements; unused parts omit defaults.
    handle_id: str = ""
    run_label: str = ""
    live_state: str = ""
    host: str = ""
    placement: str = ""

    # P2.11 (#1128): one message-an-agent grammar for step-boundary queueing,
    # relay tasks/update injection, and finished-child wake supersession.
    message_action: str = ""
    supersedes_handle_id: str = ""
    superseded_by_handle_id: str = ""

    # P2.14 (#1131): UI-facing twin of a consumed background-task notification.
    # The existing text injection remains the model-grounding lane.
    task_id: str = ""
    job_id: str = ""
    exit_status: str = ""
    artifact_ref: str = ""

    # tool_call / tool_result. CLIO emits these as live SSE parts when
    # MCP tools start/finish so clients can show progress before the
    # final assistant message metadata is attached.
    call_id: str = ""
    tool_name: str = ""
    # Curated human title for a NATIVE tool's ``tool_call`` part, declared at
    # tool registration (gact/agents/tool_instrumentation.py) and sanitized
    # there (<=80 chars, control chars stripped). Empty for uncurated tools;
    # native tools never carry a server_title.
    tool_title: str = ""
    # The model's reasoning for THIS turn, carried on the action part itself
    # (#732): one LLM turn = text (thought, maybe thinking) + the action it
    # chose, as a single ordered event. Populated on ``tool_call`` (the step
    # thought) and on ``expert_handoff`` (the orchestrator's delegation
    # reasoning) so a client renders ``text -> action`` straight from wire order
    # with no join against the telemetry channel. The tool RESPONSE is a separate
    # ``tool_result`` event (the call->response gap can be large).
    thought: str = ""
    input: dict[str, Any] = Field(default_factory=dict)
    content: list["Part"] = Field(default_factory=list)
    is_error: bool = False
    cached: bool = False
    duration_ms: float = 0.0
    run_duration_ms: float = 0.0
    wait_duration_ms: float = 0.0
    approval_waits: list[dict[str, Any]] = Field(default_factory=list)
    startup_duration_ms: float = 0.0
    startups: list[dict[str, Any]] = Field(default_factory=list)
    # tool_result (#1190): the MCP result's ``structuredContent`` payload, served
    # at the part TOP LEVEL — the exact path the UI render ladder reads
    # (gact-tui ``extractStructuredContent`` → ``part['structured_content']``).
    # ONE home: never mirrored into ``metadata``. Wire/UI-only — the model-facing
    # ReAct observation is the independent ``model_text`` serialization built at
    # the execution boundary (tools/mcp_executor.py::_result_to_text) and never
    # reads this field. ``None`` = absent on the wire (``to_wire`` drops defaults).
    structured_content: Optional[Any] = None
    presentation: Optional[dict[str, Any]] = None

    # tool_result (#1188 MCP content-block half): the MCP result's typed
    # ``content`` blocks (``TextContent``/``ImageContent``/``AudioContent``/
    # ``EmbeddedResource``/``ResourceLink``), preserved verbatim (camelCase,
    # ``_meta`` stripped) instead of being flattened into the single
    # ``content[0].text`` preview. An oversized binary payload (image/audio
    # ``data``, an embedded resource ``blob``) is already bounded by the typed
    # elision marker applied at the source (``tools/mcp_results.py``'s
    # ``_public_content``) -- never raw, unbounded base64. Wire-only, like
    # ``structured_content``: the model-facing observation is the independent
    # ``model_text`` built at the execution boundary
    # (``tools/mcp_executor.py::_result_to_text``), which never carries these
    # bytes either (a placeholder only). ``None`` = absent on the wire.
    content_blocks: Optional[list[dict[str, Any]]] = None

    # resource_link (SPEC §4.5 core type; #968). Reused to give a generated ARTIFACT
    # outbound wire identity (#966.9): ``uri`` is ``artifact://<ws>/<name>@vN`` (or
    # ``ui://…`` for a ``ui_payload``), ``server_id`` the ``clio-artifacts`` sentinel,
    # ``name`` the artifact name; the identity/provenance block rides ``metadata``.
    uri: str = ""
    name: str = ""
    server_id: str = ""

    # mcp_app (MCP Apps 2026-01-26). This is a public capability reference,
    # never the tool result's private ``_meta``. The host resolves ``data_ref``
    # from its session-local registry and reads ``resource_uri`` only from the
    # exact ``source_server`` that produced the originating tool result.
    app_instance_id: str = ""
    resource_uri: str = ""
    source_server: str = ""
    data_ref: str = ""
    mime_type: str = ""
    height: int = 0
    #: ``inline`` or ``fullscreen`` (a workbench tab) when the part was made (MA1);
    #: the descriptor carries the record's current mode.
    display_mode: str = ""

    # file_diff (BBB21): a file the agent changed with fs_write_file / fs_edit_file,
    # recorded ``applied`` (gact/file_changes.py). The session's diff ledger, not the
    # part, holds what Undo needs (``POST /v1/sessions/{sid}/diffs/revert``).
    path: str = ""
    unified_diff: str = ""
    status: str = ""  # "applied"
    # iowarp/clio-agent — capabilities.edit_modes: which mode the
    # session was in when this diff was produced. "diff" = unified_diff
    # is the canonical view; "whole" = render new_content full;
    # "patch" = both fields meaningful. Read by the TUI for rendering.
    edit_mode: str = ""
    lines_added: int = 0
    lines_removed: int = 0

    # The stored ``compaction`` part (SPEC §4.5): READ ONLY. A compaction is recorded as
    # an ``injection`` part with ``source: "summarization"`` (``trigger`` = auto|manual,
    # ``compaction_id``); an old stored one is read as that record
    # (``gact.summarization_record``).
    summary: str = ""
    auto: bool = False
    compacted_message_ids: list[str] = Field(default_factory=list)
    trigger: str = ""
    compaction_id: str = ""
    # notice part: a UI/provenance record the model is never told (``source`` names
    # it, e.g. ``compaction_failed``; ``code`` is the typed error code).
    code: str = ""

    # action_card part (frozen wire contract, SPOTTER MVP): a generic in-transcript
    # notification/action card. ``source`` is the emitter identity (free string,
    # e.g. ``"spotter-ai"``); ``severity`` is an open string (MVP: info/warning/
    # critical); ``title``/``body`` are the headline/detail text. Card lifecycle
    # reuses the existing shared ``status`` field above (MVP always ``"active"``,
    # future ``"resolved"``) rather than a second field carrying the same concept.
    # ``actions`` is a list of ``{id, label, enabled, behavior}`` objects — ``behavior``
    # is an OPEN discriminated union on ``kind`` (``focus_session`` / ``stub`` today,
    # ``resolve_permission`` designed-for); clients render an unknown ``kind`` as a
    # disabled button rather than crash (SPEC §8.3 open-union rule).
    source: str = ""
    severity: str = ""
    title: str = ""
    body: str = ""
    actions: list[dict[str, Any]] = Field(default_factory=list)

    # A2UI surface state is transcript-owned. Every mutation carries the exact
    # ordered protocol messages that produced it; projections fold these parts
    # to reconstruct the current surface on reconnect. ``a2ui_protocol_version``
    # versions the persisted payload independently from the surrounding GACT
    # envelope so an unknown future record can be quarantined visibly.
    surface_id: str = ""
    a2ui_protocol_version: str = ""
    a2ui_messages: list[dict[str, Any]] = Field(default_factory=list)

    # A2UI action lifecycle records (S5, docs/design/a2ui-compat-campaign-
    # 2026-09.md) are a SIBLING part type on the same ledger: ``type=
    # "a2ui_action"``, ``surface_id`` (above) identifies the target surface,
    # ``a2ui_protocol_version`` (above) is stamped the same way. The record's
    # own shape (envelope, state, delivery, idempotency, correlation,
    # narration) is owned entirely by ``gact/a2ui_actions/record.py`` -- this
    # part carries it opaquely, exactly like ``a2ui_messages`` carries the raw
    # server-message batch above (no accretion: the shape lives in the owner
    # package, not spread across typed Part fields).
    a2ui_action_record: dict[str, Any] = Field(default_factory=dict)

    def to_wire(self) -> dict[str, Any]:
        """Project this part to its wire dict via ``exclude_defaults`` (omitempty:
        a part populates only its own ``type``'s fields; the rest sit at
        ``""``/``0``/``[]``/``False`` and are dropped). The ``id``/``type``/``agent_id``
        triple is force-kept so a client can always attribute a part; ``content`` recurses.
        """

        wire = self.model_dump(
            exclude_defaults=True,
            exclude={"content"} if self.content else None,
        )
        wire["id"] = self.id
        wire["type"] = self.type
        wire["agent_id"] = self.agent_id
        # A recorded zero is timing evidence; an old result without a measurement
        # must still omit the default rather than invent a zero-duration call.
        if self.type == "tool_result" and "duration_ms" in self.model_fields_set:
            wire["duration_ms"] = self.duration_ms
            if "run_duration_ms" in self.model_fields_set:
                wire["run_duration_ms"] = self.run_duration_ms
            if "wait_duration_ms" in self.model_fields_set:
                wire["wait_duration_ms"] = self.wait_duration_ms
            if "startup_duration_ms" in self.model_fields_set:
                wire["startup_duration_ms"] = self.startup_duration_ms
        if self.content:
            wire["content"] = [child.to_wire() for child in self.content]
        return wire
