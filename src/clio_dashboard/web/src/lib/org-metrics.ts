import { t } from "@lingui/core/macro";
import type {
  CapabilityUsageRow,
  CohortUsageRow,
  ConsoleBudgetsConfig,
  ConsolePageId,
  FailureHotspotRow,
  FleetClientRow,
  ModelUsageRow,
  RolloutRingSummary,
  TelemetrySummary,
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
  category: "budget" | "reliability" | "fleet" | "policy" | "posture";
  title: string;
  detail: string;
  targetPage: ConsolePageId;
  filterOrgUnit?: string;
  filterErrorCode?: string;
  actionKind: "inspect" | "review";
}

export function windowDays(window: TimeWindowPreset): number {
  if (window === "24h") return 1;
  if (window === "7d") return 7;
  if (window === "90d") return 90;
  return 30;
}

export function projectMonthlySpend(spendUsd: number, window: TimeWindowPreset): number {
  const days = windowDays(window);
  if (days <= 0) return spendUsd;
  return (spendUsd / days) * 30;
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
  rollouts: RolloutRingSummary[],
  _summary: TelemetrySummary | null,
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

  const topFailure = [...failures].sort((a, b) => b.occurrences - a.occurrences)[0];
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

  const versions = [...new Set(clients.map((c) => c.client_version).filter(Boolean))].sort();
  if (versions.length > 1) {
    const newest = versions[versions.length - 1];
    const outdated = clients.filter((c) => c.client_version && c.client_version !== newest).length;
    if (outdated > 0) {
      items.push({
        id: "fleet-outdated",
        severity: "warning",
        category: "fleet",
        title: t`${outdated} hosts behind ${newest}`,
        detail: t`${rollouts.length} rollout rings active across ${versions.length} versions`,
        targetPage: "fleet",
        actionKind: "inspect",
      });
    }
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
