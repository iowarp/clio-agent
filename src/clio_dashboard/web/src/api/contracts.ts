/**
 * TypeScript contracts mirroring clio-schemas v0.9.8 (clio_schemas/telemetry.py
 * and policy_profile.py). Strictly Plane B operational & capability telemetry:
 * zero prompts, tool arguments/outputs, file paths, or artifact lineage edges.
 */

export type TelemetryScope = "local" | "organization";
export type CapabilityKind = "tool" | "skill" | "viewer" | "compute_adapter";
export type RuntimePosture = "healthy" | "degraded" | "error";
export type HostOsType = "windows" | "darwin" | "linux";
export type RolloutRing = "canary" | "pilot" | "general";
export type AgenticProvenanceStore = "native" | "flowcept";
export type ArtifactProvenanceProvider = "native" | "cmf";
export type SpoolConfirmationStatus =
  | "confirmed"
  | "pending"
  | "flowcept_confirmation_unavailable"
  | "disabled";

export interface TelemetrySummary {
  scope: TelemetryScope;
  window_start: string;
  window_end: string;
  total_turns: number;
  successful_turns: number;
  failed_turns: number;
  cancelled_turns: number;
  active_seats: number;
  active_sessions: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_creation_tokens: number;
  reasoning_tokens: number;
  total_tokens: number;
  estimated_cost_usd: number;
  cache_hit_ratio: number;
  turn_latency_p50_ms: number;
  turn_latency_p95_ms: number;
  llm_latency_p50_ms: number;
  llm_latency_p95_ms: number;
  success_rate: number;
  host_posture: RuntimePosture;
  degraded_hosts: number;
}

export interface TelemetryTimeseriesPoint {
  bucket_start: string;
  bucket_end: string;
  turns: number;
  failed_turns: number;
  active_seats: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  reasoning_tokens: number;
  estimated_cost_usd: number;
  turn_latency_p50_ms: number;
  turn_latency_p95_ms: number;
  error_count: number;
  rate_limit_errors: number;
}

export interface ModelUsageRow {
  provider_id: string;
  model_id: string;
  org_unit: string;
  request_count: number;
  error_count: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_creation_tokens: number;
  reasoning_tokens: number;
  estimated_cost_usd: number;
  cache_hit_ratio: number;
  latency_p50_ms: number;
  latency_p95_ms: number;
}

export interface CapabilityUsageRow {
  capability_kind: CapabilityKind;
  capability_name: string;
  tool_family: string;
  org_unit: string;
  invocations: number;
  success_count: number;
  failure_count: number;
  success_rate: number;
  duration_p50_ms: number;
  duration_p95_ms: number;
  active_seats: number;
}

export interface FailureHotspotRow {
  error_code: string;
  operation_name: string;
  provider_id: string;
  model_id: string;
  capability_name: string;
  org_unit: string;
  occurrences: number;
  affected_seats: number;
  latency_p99_ms: number;
  first_seen_at: string;
  last_seen_at: string;
  sample_session_id: string | null;
}

export interface FleetClientRow {
  seat_id: string;
  org_unit: string;
  client_version: string;
  os_type: HostOsType;
  host_arch: string;
  rollout_ring: RolloutRing;
  policy_profile_id: string;
  policy_version: string;
  policy_drift: boolean;
  sandbox_posture: RuntimePosture;
  clio_core_posture: RuntimePosture;
  provenance_queue_posture: RuntimePosture;
  spool_queued_bytes: number;
  turns_in_window: number;
  last_seen_at: string;
}

export interface TelemetryStorageStatus {
  agentic_store: AgenticProvenanceStore;
  artifacts_provider: ArtifactProvenanceProvider;
  native_active_bytes: number;
  native_rotated_bytes: number;
  native_rotated_segments: number;
  native_max_total_mb: number;
  native_retention_days: number;
  flowcept_spool_bytes: number;
  flowcept_spool_segments: number;
  flowcept_spool_max_mb: number;
  flowcept_confirmation_status: SpoolConfirmationStatus;
  otel_enabled: boolean;
  otel_spool_queued_bytes: number;
  otel_spool_failed_batches: number;
  otel_spool_max_mb: number;
  otel_spool_max_age_days: number;
  free_disk_mb: number;
}

export interface CohortUsageRow {
  org_unit: string;
  active_seats: number;
  turns: number;
  failed_turns: number;
  total_tokens: number;
  estimated_cost_usd: number;
  cache_hit_ratio: number | null;
  success_rate: number;
  turn_latency_p95_ms: number | null;
}

export interface RolloutRingSummary {
  rollout_ring: RolloutRing;
  client_version: string;
  active_seats: number;
  turns: number;
  success_rate: number | null;
  turn_latency_p95_ms: number | null;
  degraded_hosts: number;
  policy_drift_count: number;
}

export type TimeWindowPreset = "24h" | "7d" | "30d" | "90d" | "custom";

export type ConsolePageId =
  | "overview"
  | "teams"
  | "models"
  | "capabilities"
  | "reliability"
  | "fleet"
  | "budgets"
  | "settings";

export interface TelemetryQueryFilters {
  window: TimeWindowPreset;
  startIso?: string;
  endIso?: string;
  orgUnit?: string;
  providerId?: string;
  modelId?: string;
  capabilityKind?: CapabilityKind | "";
  rolloutRing?: RolloutRing | "";
  errorCode?: string;
  search?: string;
}

export interface CollectorSourceRow {
  source: string;
  user_agent: string;
  batches: number;
  accepted_items: number;
  stripped_attributes: number;
  last_seen_at: string;
}

export interface RecentIngestBatch {
  received_at: string;
  signal: string;
  source: string;
  accepted: number;
  stripped_forbidden_attributes: number;
}

export interface ConsoleSettings {
  mode: string;
  privacy_mode: string;
  bind_address: string;
  storage_dir: string;
  retention_days: number;
  ingest_auth_required: boolean;
  started_at: string;
  last_received_at: string | null;
  otlp_endpoints: {
    traces: string;
    metrics: string;
    logs: string;
    health: string;
  };
  totals: {
    batches: number;
    spans: number;
    metrics: number;
    logs: number;
    stripped_forbidden_attributes: number;
    rejected_auth_requests: number;
  };
  collectors: CollectorSourceRow[];
  recent_batches: RecentIngestBatch[];
  forbidden_attributes_blocked: string[];
}

export interface TeamBudgetConfig {
  org_unit: string;
  monthly_budget_usd: number;
  licensed_seats: number;
  alert_threshold_pct: number;
}

export interface ConsoleBudgetsConfig {
  currency: string;
  period: string;
  org_monthly_budget_usd: number;
  org_licensed_seats: number;
  default_alert_threshold_pct: number;
  teams: TeamBudgetConfig[];
  updated_at: string | null;
}
