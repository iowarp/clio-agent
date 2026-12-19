import { t } from "@lingui/core/macro";
import type {
  CapabilityUsageRow,
  CohortUsageRow,
  ConsoleBudgetsConfig,
  ConsolePageId,
  ConsoleSettings,
  FailureHotspotRow,
  FleetClientRow,
  ModelUsageRow,
  RolloutRing,
  RuntimePosture,
  TelemetrySummary,
  TelemetryTimeseriesPoint,
  TimeWindowPreset,
} from "@/api/contracts";
import { humanizeIdentifier } from "@/components/dashboard/failure-labels";

export type HealthTone = "healthy" | "warning" | "critical";

export interface EnrichedTeamRow extends CohortUsageRow {
  monthly_budget_usd: number;
  licensed_seats: number;
  alert_threshold_pct: number;
  budget_utilization_pct: number | null;
  projected_monthly_spend_usd: number;
  adoption_pct: number | null;
  degraded_hosts: number;
  policy_drift_hosts: number;
  failure_occurrences: number;
  health: HealthTone;
}

export interface AttentionItem {
  id: string;
  severity: "critical" | "warning";
  category: "budget" | "reliability" | "fleet" | "policy" | "posture" | "security";
  title: string;
  detail: string;
  targetPage: ConsolePageId;
  filterOrgUnit?: string;
  filterErrorCode?: string;
  actionKind: "inspect" | "review";
}

export interface ReleaseGroupSummary {
  release_group: RolloutRing;
  active_seats: number;
  degraded_hosts: number;
  policy_drift_count: number;
  versions: string[];
}

export interface ClientVersionSummary {
  client_version: string;
  active_seats: number;
  degraded_hosts: number;
  policy_drift_count: number;
  release_groups: RolloutRing[];
}

export interface GroupedFailureIssue {
  key: string;
  error_code: string;
  operation_name: string;
  operation_names: string[];
  capability_name: string;
  provider_id: string;
  model_id: string;
  models: string[];
  occurrences: number;
  affected_seats: number;
  teams: string[];
  latency_p95_ms: number;
  first_seen_at: string;
  last_seen_at: string;
  sample_traces: Array<{
    org_unit: string;
    operation_name: string;
    provider_id: string;
    model_id: string;
    models: string[];
    occurrences: number;
    sample_session_id: string | null;
    last_seen_at: string;
  }>;
}

export function windowDays(window: TimeWindowPreset): number {
  if (window === "24h") return 1;
  if (window === "7d") return 7;
  if (window === "90d") return 90;
  return 30;
}

export function windowComparisonLabel(window: TimeWindowPreset): string {
  if (window === "24h") return t`vs previous 24 hours`;
  if (window === "7d") return t`vs previous 7 days`;
  if (window === "90d") return t`vs previous 90 days`;
  if (window === "30d") return t`vs previous 30 days`;
  return t`vs previous period`;
}

export function projectMonthlySpend(spendUsd: number, window: TimeWindowPreset): number {
  const days = windowDays(window);
  if (days <= 0) return spendUsd;
  return (spendUsd / days) * 30;
}

/**
 * Forecast 30-day budget-period spend from the trailing burn rate in the
 * timeseries (trailing 7 active days for 30d/90d windows, or observed buckets
 * for shorter windows), falling back to linear window projection when empty.
 */
export function forecastMonthlySpend(
  spendUsd: number,
  timeseries: TelemetryTimeseriesPoint[],
  window: TimeWindowPreset,
): number {
  const active = timeseries.filter((pt) => pt.turns > 0 || pt.estimated_cost_usd > 0);
  if (active.length === 0) {
    return projectMonthlySpend(spendUsd, window);
  }
  const trailingCount = window === "30d" || window === "90d" ? Math.min(7, active.length) : active.length;
  const slice = active.slice(-trailingCount);
  let sliceSpend = 0;
  let sliceDays = 0;
  for (const pt of slice) {
    sliceSpend += pt.estimated_cost_usd;
    const startMs = Date.parse(pt.bucket_start);
    const endMs = Date.parse(pt.bucket_end);
    if (Number.isFinite(startMs) && Number.isFinite(endMs) && endMs > startMs) {
      sliceDays += (endMs - startMs) / 86_400_000;
    } else {
      sliceDays += window === "24h" ? 1 / 24 : 1;
    }
  }
  if (sliceDays <= 0) return projectMonthlySpend(spendUsd, window);
  return (sliceSpend / sliceDays) * 30;
}

export function describeTeamStatus(team: EnrichedTeamRow): {
  tone: RuntimePosture;
  label: string;
} {
  if (team.budget_utilization_pct !== null && team.budget_utilization_pct >= 100) {
    return { tone: "error", label: t`Over budget` };
  }
  if (team.success_rate < 0.9) {
    return { tone: "error", label: t`Low success rate` };
  }
  if (team.degraded_hosts >= 2) {
    return { tone: "error", label: t`Degraded hosts` };
  }
  if (
    team.budget_utilization_pct !== null &&
    team.budget_utilization_pct >= team.alert_threshold_pct
  ) {
    return { tone: "degraded", label: t`Near budget` };
  }
  if (team.degraded_hosts > 0) {
    return { tone: "degraded", label: t`Degraded host` };
  }
  if (team.policy_drift_hosts > 0) {
    return { tone: "degraded", label: t`Policy drift` };
  }
  if (team.success_rate < 0.96) {
    return { tone: "degraded", label: t`Elevated errors` };
  }
  return { tone: "healthy", label: t`Healthy` };
}

export function summarizeReleaseGroups(
  clients: FleetClientRow[],
): ReleaseGroupSummary[] {
  const order: Record<string, number> = { canary: 0, pilot: 1, general: 2 };
  const map = new Map<
    RolloutRing,
    {
      active_seats: number;
      degraded_hosts: number;
      policy_drift_count: number;
      versions: Set<string>;
    }
  >();
  for (const c of clients) {
    const group: RolloutRing = c.rollout_ring || "general";
    const acc = map.get(group) ?? {
      active_seats: 0,
      degraded_hosts: 0,
      policy_drift_count: 0,
      versions: new Set<string>(),
    };
    acc.active_seats += 1;
    if (
      c.sandbox_posture !== "healthy" ||
      c.clio_core_posture !== "healthy" ||
      c.provenance_queue_posture !== "healthy"
    ) {
      acc.degraded_hosts += 1;
    }
    if (c.policy_drift) acc.policy_drift_count += 1;
    if (c.client_version) acc.versions.add(c.client_version);
    map.set(group, acc);
  }
  return Array.from(map.entries())
    .map(([release_group, acc]) => ({
      release_group,
      active_seats: acc.active_seats,
      degraded_hosts: acc.degraded_hosts,
      policy_drift_count: acc.policy_drift_count,
      versions: Array.from(acc.versions).sort().reverse(),
    }))
    .sort((a, b) => (order[a.release_group] ?? 9) - (order[b.release_group] ?? 9));
}

export function summarizeClientVersions(
  clients: FleetClientRow[],
): ClientVersionSummary[] {
  const map = new Map<
    string,
    {
      active_seats: number;
      degraded_hosts: number;
      policy_drift_count: number;
      release_groups: Set<RolloutRing>;
    }
  >();
  for (const c of clients) {
    const ver = c.client_version || "unknown";
    const acc = map.get(ver) ?? {
      active_seats: 0,
      degraded_hosts: 0,
      policy_drift_count: 0,
      release_groups: new Set<RolloutRing>(),
    };
    acc.active_seats += 1;
    if (
      c.sandbox_posture !== "healthy" ||
      c.clio_core_posture !== "healthy" ||
      c.provenance_queue_posture !== "healthy"
    ) {
      acc.degraded_hosts += 1;
    }
    if (c.policy_drift) acc.policy_drift_count += 1;
    acc.release_groups.add(c.rollout_ring || "general");
    map.set(ver, acc);
  }
  return Array.from(map.entries())
    .map(([client_version, acc]) => ({
      client_version,
      active_seats: acc.active_seats,
      degraded_hosts: acc.degraded_hosts,
      policy_drift_count: acc.policy_drift_count,
      release_groups: Array.from(acc.release_groups),
    }))
    .sort((a, b) => b.client_version.localeCompare(a.client_version, undefined, { numeric: true }));
}

export function groupFailuresIntoIssues(
  failures: FailureHotspotRow[],
): GroupedFailureIssue[] {
  const map = new Map<
    string,
    {
      error_code: string;
      operation_name: string;
      operation_names: Set<string>;
      capability_name: string;
      provider_id: string;
      model_id: string;
      models: Set<string>;
      occurrences: number;
      affected_seats: number;
      teams: Set<string>;
      latency_p95_ms: number;
      first_seen_at: string;
      last_seen_at: string;
      by_team: Map<
        string,
        {
          org_unit: string;
          operation_name: string;
          provider_id: string;
          model_id: string;
          models: Set<string>;
          occurrences: number;
          sample_session_id: string | null;
          last_seen_at: string;
        }
      >;
    }
  >();

  for (const f of failures) {
    // Group by error code + capability so rows that differ only by span
    // (e.g. clio.turn vs chat for rate_limit or timeout) merge into one issue.
    const key = `${f.error_code}::${f.capability_name || ""}`;
    const teamKey = f.org_unit || "unassigned";
    const modelLabel = f.model_id
      ? f.provider_id
        ? `${f.provider_id} / ${f.model_id}`
        : f.model_id
      : "";
    const existing = map.get(key);
    if (!existing) {
      const teams = new Set<string>();
      if (f.org_unit) teams.add(f.org_unit);
      const operation_names = new Set<string>();
      if (f.operation_name) operation_names.add(f.operation_name);
      const models = new Set<string>();
      if (f.model_id) models.add(f.model_id);
      const teamModels = new Set<string>();
      if (modelLabel) teamModels.add(modelLabel);
      const by_team = new Map();
      by_team.set(teamKey, {
        org_unit: teamKey,
        operation_name: f.operation_name,
        provider_id: f.provider_id,
        model_id: f.model_id,
        models: teamModels,
        occurrences: f.occurrences,
        sample_session_id: f.sample_session_id,
        last_seen_at: f.last_seen_at,
      });
      map.set(key, {
        error_code: f.error_code,
        operation_name: f.operation_name,
        operation_names,
        capability_name: f.capability_name,
        provider_id: f.provider_id,
        model_id: f.model_id,
        models,
        occurrences: f.occurrences,
        affected_seats: f.affected_seats,
        teams,
        latency_p95_ms: f.latency_p99_ms,
        first_seen_at: f.first_seen_at,
        last_seen_at: f.last_seen_at,
        by_team,
      });
    } else {
      existing.occurrences += f.occurrences;
      existing.affected_seats += f.affected_seats;
      if (f.org_unit) existing.teams.add(f.org_unit);
      if (f.operation_name) existing.operation_names.add(f.operation_name);
      if (f.model_id) existing.models.add(f.model_id);
      if (f.latency_p99_ms > existing.latency_p95_ms) {
        existing.latency_p95_ms = f.latency_p99_ms;
      }
      if (f.first_seen_at && (!existing.first_seen_at || f.first_seen_at < existing.first_seen_at)) {
        existing.first_seen_at = f.first_seen_at;
      }
      if (f.last_seen_at && (!existing.last_seen_at || f.last_seen_at > existing.last_seen_at)) {
        existing.last_seen_at = f.last_seen_at;
      }
      if (!existing.model_id && f.model_id) {
        existing.provider_id = f.provider_id;
        existing.model_id = f.model_id;
      }
      const teamAcc = existing.by_team.get(teamKey);
      if (!teamAcc) {
        const teamModels = new Set<string>();
        if (modelLabel) teamModels.add(modelLabel);
        existing.by_team.set(teamKey, {
          org_unit: teamKey,
          operation_name: f.operation_name,
          provider_id: f.provider_id,
          model_id: f.model_id,
          models: teamModels,
          occurrences: f.occurrences,
          sample_session_id: f.sample_session_id,
          last_seen_at: f.last_seen_at,
        });
      } else {
        teamAcc.occurrences += f.occurrences;
        if (modelLabel) teamAcc.models.add(modelLabel);
        if (!teamAcc.model_id && f.model_id) {
          teamAcc.provider_id = f.provider_id;
          teamAcc.model_id = f.model_id;
        }
        if (f.last_seen_at && (!teamAcc.last_seen_at || f.last_seen_at > teamAcc.last_seen_at)) {
          teamAcc.last_seen_at = f.last_seen_at;
        }
        if (!teamAcc.sample_session_id && f.sample_session_id) {
          teamAcc.sample_session_id = f.sample_session_id;
        }
      }
    }
  }

  return Array.from(map.entries())
    .map(([key, acc]) => ({
      key,
      error_code: acc.error_code,
      operation_name: acc.operation_name,
      operation_names: Array.from(acc.operation_names).sort(),
      capability_name: acc.capability_name,
      provider_id: acc.provider_id,
      model_id: acc.model_id,
      models: Array.from(acc.models).sort(),
      occurrences: acc.occurrences,
      affected_seats: acc.affected_seats,
      teams: Array.from(acc.teams).sort(),
      latency_p95_ms: acc.latency_p95_ms,
      first_seen_at: acc.first_seen_at,
      last_seen_at: acc.last_seen_at,
      sample_traces: Array.from(acc.by_team.values())
        .map((tr) => ({
          org_unit: tr.org_unit,
          operation_name: tr.operation_name,
          provider_id: tr.provider_id,
          model_id: tr.model_id,
          models: Array.from(tr.models).sort(),
          occurrences: tr.occurrences,
          sample_session_id: tr.sample_session_id,
          last_seen_at: tr.last_seen_at,
        }))
        .sort((a, b) => b.occurrences - a.occurrences || a.org_unit.localeCompare(b.org_unit)),
    }))
    .sort((a, b) => b.occurrences - a.occurrences);
}

export function computePctDelta(current: number, previous: number | null | undefined): number | null {
  if (previous === null || previous === undefined || !Number.isFinite(previous) || previous <= 0) {
    return null;
  }
  return ((current - previous) / Math.abs(previous)) * 100;
}

export function computePointDelta(current: number, previous: number | null | undefined): number | null {
  if (previous === null || previous === undefined || !Number.isFinite(previous)) return null;
  return (current - previous) * 100;
}

export function enrichTeams(
  cohorts: CohortUsageRow[],
  models: ModelUsageRow[],
  clients: FleetClientRow[],
  failures: FailureHotspotRow[],
  budgets: ConsoleBudgetsConfig,
  window: TimeWindowPreset,
): EnrichedTeamRow[] {
  const budgetByTeam = new Map(budgets.teams.map((b) => [b.org_unit, b]));

  // Derive cache hit & P95 latency per team from model rows when cohort omits them.
  const modelAgg = new Map<
    string,
    { input: number; cacheRead: number; maxP95: number }
  >();
  for (const m of models) {
    const key = m.org_unit || "unassigned";
    const acc = modelAgg.get(key) ?? { input: 0, cacheRead: 0, maxP95: 0 };
    acc.input += m.input_tokens;
    acc.cacheRead += m.cache_read_tokens;
    if (m.latency_p95_ms > acc.maxP95) acc.maxP95 = m.latency_p95_ms;
    modelAgg.set(key, acc);
  }

  const hostAgg = new Map<
    string,
    { total: number; degraded: number; drift: number }
  >();
  for (const c of clients) {
    const key = c.org_unit || "unassigned";
    const acc = hostAgg.get(key) ?? { total: 0, degraded: 0, drift: 0 };
    acc.total += 1;
    if (
      c.sandbox_posture !== "healthy" ||
      c.clio_core_posture !== "healthy" ||
      c.provenance_queue_posture !== "healthy"
    ) {
      acc.degraded += 1;
    }
    if (c.policy_drift) {
      acc.drift += 1;
    }
    hostAgg.set(key, acc);
  }

  const failAgg = new Map<string, number>();
  for (const f of failures) {
    const key = f.org_unit || "unassigned";
    failAgg.set(key, (failAgg.get(key) ?? 0) + f.occurrences);
  }

  return cohorts
    .map((row) => {
      const teamName = row.org_unit || "unassigned";
      const m = modelAgg.get(teamName);
      const derivedCache =
        row.cache_hit_ratio !== null
          ? row.cache_hit_ratio
          : m && m.input + m.cacheRead > 0
            ? m.cacheRead / (m.input + m.cacheRead)
            : null;
      const derivedP95 =
        row.turn_latency_p95_ms !== null
          ? row.turn_latency_p95_ms
          : m && m.maxP95 > 0
            ? m.maxP95
            : null;

      const cfg = budgetByTeam.get(teamName);
      const hosts = hostAgg.get(teamName) ?? { total: 0, degraded: 0, drift: 0 };
      const monthlyBudget = cfg?.monthly_budget_usd ?? 0;
      const licensedSeats = cfg?.licensed_seats ?? Math.max(row.active_seats, hosts.total);
      const thresholdPct = cfg?.alert_threshold_pct ?? budgets.default_alert_threshold_pct ?? 85;
      const projectedSpend = projectMonthlySpend(row.estimated_cost_usd, window);
      const utilizationPct =
        monthlyBudget > 0 ? (row.estimated_cost_usd / monthlyBudget) * 100 : null;
      const adoptionPct =
        licensedSeats > 0 ? Math.min(100, (row.active_seats / licensedSeats) * 100) : null;
      const failOcc = failAgg.get(teamName) ?? 0;

      let health: HealthTone = "healthy";
      if (
        (utilizationPct !== null && utilizationPct >= 100) ||
        row.success_rate < 0.9 ||
        hosts.degraded >= 2
      ) {
        health = "critical";
      } else if (
        (utilizationPct !== null && utilizationPct >= thresholdPct) ||
        row.success_rate < 0.96 ||
        hosts.degraded > 0 ||
        hosts.drift > 0
      ) {
        health = "warning";
      }

      return {
        ...row,
        org_unit: teamName,
        cache_hit_ratio: derivedCache,
        turn_latency_p95_ms: derivedP95,
        monthly_budget_usd: monthlyBudget,
        licensed_seats: licensedSeats,
        alert_threshold_pct: thresholdPct,
        budget_utilization_pct: utilizationPct,
        projected_monthly_spend_usd: projectedSpend,
        adoption_pct: adoptionPct,
        degraded_hosts: hosts.degraded,
        policy_drift_hosts: hosts.drift,
        failure_occurrences: failOcc,
        health,
      };
    })
    .sort((a, b) => b.estimated_cost_usd - a.estimated_cost_usd);
}

export function buildAttentionItems(
  teams: EnrichedTeamRow[],
  failures: FailureHotspotRow[],
  clients: FleetClientRow[],
  _summary: TelemetrySummary | null,
  settings?: ConsoleSettings | null,
): AttentionItem[] {
  void _summary;
  const items: AttentionItem[] = [];

  for (const team of teams) {
    if (team.budget_utilization_pct !== null && team.budget_utilization_pct >= 100) {
      const pct = team.budget_utilization_pct.toFixed(0);
      const cap = team.monthly_budget_usd.toFixed(0);
      items.push({
        id: `budget-over-${team.org_unit}`,
        severity: "critical",
        category: "budget",
        title: t`${team.org_unit} over monthly budget`,
        detail: t`${pct}% of $${cap} used`,
        targetPage: "budgets",
        filterOrgUnit: team.org_unit,
        actionKind: "review",
      });
    } else if (
      team.budget_utilization_pct !== null &&
      team.budget_utilization_pct >= team.alert_threshold_pct
    ) {
      const pct = team.budget_utilization_pct.toFixed(0);
      const cap = team.monthly_budget_usd.toFixed(0);
      items.push({
        id: `budget-warn-${team.org_unit}`,
        severity: "warning",
        category: "budget",
        title: t`${team.org_unit} approaching budget`,
        detail: t`${pct}% of $${cap} used`,
        targetPage: "budgets",
        filterOrgUnit: team.org_unit,
        actionKind: "review",
      });
    }
  }

  const groupedFailures = groupFailuresIntoIssues(failures);
  const topFailure = groupedFailures[0];
  if (topFailure && topFailure.occurrences >= 5) {
    const cap = humanizeIdentifier(topFailure.capability_name || topFailure.operation_name || "");
    const label =
      topFailure.error_code === "tool_error"
        ? cap
          ? t`Tool call failed: ${cap}`
          : t`Tool call failed`
        : topFailure.error_code === "rate_limit"
          ? t`Provider rate limit reached`
          : topFailure.error_code === "timeout"
            ? t`Operation timed out`
            : topFailure.error_code === "sandbox_denied"
              ? t`Sandbox policy denied`
              : humanizeIdentifier(topFailure.error_code);
    items.push({
      id: `failure-${topFailure.error_code}-${topFailure.operation_name}`,
      severity: topFailure.occurrences >= 25 ? "critical" : "warning",
      category: "reliability",
      title: t`Failure hotspot: ${label}`,
      detail: t`${topFailure.occurrences} events across ${topFailure.affected_seats} seats`,
      targetPage: "reliability",
      filterErrorCode: topFailure.error_code,
      actionKind: "inspect",
    });
  }

  const degradedCount = clients.filter(
    (c) =>
      c.sandbox_posture !== "healthy" ||
      c.clio_core_posture !== "healthy" ||
      c.provenance_queue_posture !== "healthy",
  ).length;
  if (degradedCount > 0) {
    items.push({
      id: "posture-degraded",
      severity: degradedCount >= 4 ? "critical" : "warning",
      category: "posture",
      title: t`${degradedCount} hosts with degraded posture`,
      detail: t`Sandbox, secret-store, or queue checks require review`,
      targetPage: "fleet",
      actionKind: "inspect",
    });
  }

  const driftCount = clients.filter((c) => c.policy_drift).length;
  if (driftCount > 0) {
    items.push({
      id: "policy-drift",
      severity: "warning",
      category: "policy",
      title: t`${driftCount} hosts with policy drift`,
      detail: t`Client policy version differs from org baseline`,
      targetPage: "fleet",
      actionKind: "review",
    });
  }

  const versionRows = summarizeClientVersions(clients);
  const groupRows = summarizeReleaseGroups(clients);
  if (versionRows.length > 1) {
    const newest = versionRows[0].client_version;
    const outdated = clients.filter((c) => c.client_version && c.client_version !== newest).length;
    if (outdated > 0) {
      items.push({
        id: "fleet-outdated",
        severity: "warning",
        category: "fleet",
        title: t`${outdated} hosts behind ${newest}`,
        detail: t`${groupRows.length} release groups active across ${versionRows.length} versions`,
        targetPage: "fleet",
        actionKind: "inspect",
      });
    }
  }

  if (settings && !settings.ingest_auth_required) {
    items.push({
      id: "ingest-auth-open",
      severity: "warning",
      category: "security",
      title: t`Ingest endpoint has no token configured`,
      detail: t`Set CLIO_CONSOLE_INGEST_TOKEN to require Bearer auth`,
      targetPage: "settings",
      actionKind: "review",
    });
  }

  return items.sort((a, b) => {
    if (a.severity !== b.severity) return a.severity === "critical" ? -1 : 1;
    return 0;
  });
}

export function groupCapabilitiesByName(
  rows: CapabilityUsageRow[],
): Array<{
  capability_name: string;
  capability_kind: CapabilityUsageRow["capability_kind"];
  tool_family: string;
  invocations: number;
  failure_count: number;
  success_rate: number;
  duration_p95_ms: number;
  active_seats: number;
  teams: string[];
}> {
  const map = new Map<
    string,
    {
      capability_name: string;
      capability_kind: CapabilityUsageRow["capability_kind"];
      tool_family: string;
      invocations: number;
      success_count: number;
      failure_count: number;
      duration_p95_ms: number;
      active_seats: number;
      teams: Set<string>;
    }
  >();

  for (const row of rows) {
    const key = `${row.capability_kind}:${row.capability_name}`;
    const acc = map.get(key) ?? {
      capability_name: row.capability_name,
      capability_kind: row.capability_kind,
      tool_family: row.tool_family,
      invocations: 0,
      success_count: 0,
      failure_count: 0,
      duration_p95_ms: 0,
      active_seats: 0,
      teams: new Set<string>(),
    };
    acc.invocations += row.invocations;
    acc.success_count += row.success_count;
    acc.failure_count += row.failure_count;
    acc.duration_p95_ms = Math.max(acc.duration_p95_ms, row.duration_p95_ms);
    acc.active_seats += row.active_seats;
    if (row.org_unit) acc.teams.add(row.org_unit);
    map.set(key, acc);
  }

  return Array.from(map.values())
    .map((item) => ({
      capability_name: item.capability_name,
      capability_kind: item.capability_kind,
      tool_family: item.tool_family,
      invocations: item.invocations,
      failure_count: item.failure_count,
      success_rate:
        item.invocations > 0 ? item.success_count / item.invocations : 1,
      duration_p95_ms: item.duration_p95_ms,
      active_seats: item.active_seats,
      teams: Array.from(item.teams).sort(),
    }))
    .sort((a, b) => b.invocations - a.invocations);
}
