import { plural } from "@lingui/core/macro";
import { useLingui } from "@lingui/react/macro";
import { Filter } from "lucide-react";
import type {
  CapabilityUsageRow,
  FailureHotspotRow,
  FleetClientRow,
  ModelUsageRow,
} from "@/api/contracts";
import { useFailurePresentation } from "@/components/dashboard/failure-labels";
import { PostureBadge } from "@/components/dashboard/posture-badge";
import { DetailSheet } from "@/components/shared/detail-sheet";
import { Button } from "@/components/ui/button";
import {
  formatCompactNumber,
  formatCurrency,
  formatLatencyMs,
  formatPercent,
  formatRelativeTime,
} from "@/lib/format";
import type { EnrichedTeamRow } from "@/lib/org-metrics";
import { cn } from "@/lib/utils";

interface TeamDetailSheetProps {
  team: EnrichedTeamRow | null;
  onClose: () => void;
  onFilterToTeam: (orgUnit: string) => void;
  models: ModelUsageRow[];
  capabilities: CapabilityUsageRow[];
  clients: FleetClientRow[];
  failures: FailureHotspotRow[];
}

export function TeamDetailSheet({
  team,
  onClose,
  onFilterToTeam,
  models,
  capabilities,
  clients,
  failures,
}: TeamDetailSheetProps) {
  const { t } = useLingui();
  const describeFailure = useFailurePresentation();

  if (!team) {
    return (
      <DetailSheet open={false} onClose={onClose} heading="">
        {null}
      </DetailSheet>
    );
  }

  const teamModels = models
    .filter((m) => (m.org_unit || "unassigned") === team.org_unit)
    .sort((a, b) => b.estimated_cost_usd - a.estimated_cost_usd);
  const teamCaps = capabilities
    .filter((c) => (c.org_unit || "unassigned") === team.org_unit)
    .sort((a, b) => b.invocations - a.invocations);
  const teamClients = clients
    .filter((c) => (c.org_unit || "unassigned") === team.org_unit)
    .sort((a, b) => b.turns_in_window - a.turns_in_window);
  const teamFailures = failures
    .filter((f) => (f.org_unit || "unassigned") === team.org_unit)
    .sort((a, b) => b.occurrences - a.occurrences);

  const utilPct = team.budget_utilization_pct ?? 0;

  return (
    <DetailSheet
      open={true}
      onClose={onClose}
      heading={team.org_unit}
      subtitle={plural(team.active_seats, {
        one: "# active seat",
        other: "# active seats",
      })}
    >
      <div className="flex flex-col gap-5">
        <div className="flex items-center justify-between gap-2">
          <PostureBadge
            posture={
              team.health === "critical"
                ? "error"
                : team.health === "warning"
                  ? "degraded"
                  : "healthy"
            }
          />
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => {
              onFilterToTeam(team.org_unit);
              onClose();
            }}
          >
            <Filter className="size-3.5" aria-hidden="true" />
            <span>{t`Filter console to team`}</span>
          </Button>
        </div>

        {team.monthly_budget_usd > 0 ? (
          <div className="rounded-lg border border-border bg-muted/30 p-3 space-y-2">
            <div className="flex items-baseline justify-between text-caption">
              <span className="text-muted-foreground">{t`Monthly budget`}</span>
              <span className="font-semibold tabular-nums text-foreground">
                {formatCurrency(team.estimated_cost_usd)} /{" "}
                {formatCurrency(team.monthly_budget_usd)}
              </span>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
              <div
                className={cn(
                  "h-full rounded-full transition-all",
                  utilPct >= 100
                    ? "bg-status-error"
                    : utilPct >= team.alert_threshold_pct
                      ? "bg-status-warn"
                      : "bg-status-ok",
                )}
                style={{ width: `${Math.min(100, utilPct)}%` }}
              />
            </div>
            <div className="flex items-center justify-between text-caption text-muted-foreground">
              <span>{t`Projected 30d: ${formatCurrency(team.projected_monthly_spend_usd)}`}</span>
              <span className="tabular-nums">{Math.round(utilPct)}%</span>
            </div>
          </div>
        ) : null}

        <dl className="grid grid-cols-2 gap-3 text-ui">
          <div className="rounded-lg border border-border p-3">
            <dt className="text-caption text-muted-foreground">{t`Turns`}</dt>
            <dd className="mt-0.5 text-kpi font-semibold tabular-nums">
              {formatCompactNumber(team.turns)}
            </dd>
          </div>
          <div className="rounded-lg border border-border p-3">
            <dt className="text-caption text-muted-foreground">{t`Success rate`}</dt>
            <dd className="mt-0.5 text-kpi font-semibold tabular-nums">
              {formatPercent(team.success_rate)}
            </dd>
          </div>
          <div className="rounded-lg border border-border p-3">
            <dt className="text-caption text-muted-foreground">{t`Cache hit`}</dt>
            <dd className="mt-0.5 text-kpi font-semibold tabular-nums">
              {team.cache_hit_ratio !== null
                ? formatPercent(team.cache_hit_ratio)
                : "—"}
            </dd>
          </div>
          <div className="rounded-lg border border-border p-3">
            <dt className="text-caption text-muted-foreground">{t`P95 latency`}</dt>
            <dd className="mt-0.5 text-kpi font-semibold tabular-nums">
              {team.turn_latency_p95_ms !== null
                ? formatLatencyMs(team.turn_latency_p95_ms)
                : "—"}
            </dd>
          </div>
        </dl>

        <section className="space-y-2">
          <h3 className="text-meta font-semibold text-foreground">
            {t`Pseudonymous seats (${teamClients.length})`}
          </h3>
          {teamClients.length === 0 ? (
            <p className="text-caption text-muted-foreground">
              {t`No host check-ins recorded for this team in the selected window.`}
            </p>
          ) : (
            <div className="divide-y divide-border/70 rounded-lg border border-border">
              {teamClients.slice(0, 8).map((c) => {
                const posture =
                  c.sandbox_posture === "error" || c.clio_core_posture === "error"
                    ? "error"
                    : c.sandbox_posture === "degraded" ||
                        c.clio_core_posture === "degraded" ||
                        c.provenance_queue_posture === "degraded"
                      ? "degraded"
                      : "healthy";
                return (
                  <div
                    key={c.seat_id}
                    className="flex items-center justify-between gap-2 px-3 py-2 text-caption"
                  >
                    <div className="min-w-0">
                      <div className="font-mono text-foreground truncate">
                        {c.seat_id}
                      </div>
                      <div className="text-muted-foreground">
                        {c.client_version} ({c.rollout_ring})
                      </div>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <span className="tabular-nums text-muted-foreground">
                        {formatRelativeTime(c.last_seen_at)}
                      </span>
                      <PostureBadge posture={posture} />
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {teamModels.length > 0 ? (
          <section className="space-y-2">
            <h3 className="text-meta font-semibold text-foreground">
              {t`Models used`}
            </h3>
            <div className="divide-y divide-border/70 rounded-lg border border-border">
              {teamModels.slice(0, 5).map((m) => (
                <div
                  key={`${m.provider_id}-${m.model_id}`}
                  className="flex items-center justify-between gap-2 px-3 py-2 text-caption"
                >
                  <div className="min-w-0">
                    <div className="font-medium text-foreground truncate">
                      {m.model_id}
                    </div>
                    <div className="text-muted-foreground">{m.provider_id}</div>
                  </div>
                  <div className="text-right tabular-nums shrink-0">
                    <div className="font-medium text-foreground">
                      {formatCurrency(m.estimated_cost_usd)}
                    </div>
                    <div className="text-muted-foreground">
                      {formatPercent(m.cache_hit_ratio)}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </section>
        ) : null}

        {teamCaps.length > 0 ? (
          <section className="space-y-2">
            <h3 className="text-meta font-semibold text-foreground">
              {t`Top capabilities`}
            </h3>
            <div className="flex flex-wrap gap-1.5">
              {teamCaps.slice(0, 8).map((c) => (
                <span
                  key={`${c.capability_kind}-${c.capability_name}`}
                  className="inline-flex items-center gap-1.5 rounded-md border border-border bg-muted/40 px-2 py-1 text-caption"
                >
                  <span className="font-medium text-foreground">
                    {c.capability_name}
                  </span>
                  <span className="tabular-nums text-muted-foreground">
                    {formatCompactNumber(c.invocations)}
                  </span>
                </span>
              ))}
            </div>
          </section>
        ) : null}

        {teamFailures.length > 0 ? (
          <section className="space-y-2">
            <h3 className="text-meta font-semibold text-foreground">
              {t`Recent failures`}
            </h3>
            <div className="divide-y divide-border/70 rounded-lg border border-border">
              {teamFailures.slice(0, 5).map((f, idx) => {
                const info = describeFailure(f);
                return (
                  <div
                    key={`${f.error_code}-${f.operation_name}-${idx}`}
                    className="flex items-center justify-between gap-2 px-3 py-2 text-caption"
                  >
                    <div className="min-w-0">
                      <div className="font-medium text-foreground truncate">
                        {info.title}
                      </div>
                      <div className="font-mono text-muted-foreground truncate">
                        {info.code}
                      </div>
                    </div>
                    <span className="font-semibold tabular-nums text-status-error shrink-0">
                      {f.occurrences}
                    </span>
                  </div>
                );
              })}
            </div>
          </section>
        ) : null}
      </div>
    </DetailSheet>
  );
}
