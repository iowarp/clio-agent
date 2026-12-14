import { useMemo, useState } from "react";
import { plural } from "@lingui/core/macro";
import { useLingui } from "@lingui/react/macro";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ShieldAlert,
} from "lucide-react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip as RechartsTooltip,
  XAxis,
  YAxis,
} from "recharts";
import type {
  ConsoleBudgetsConfig,
  ConsolePageId,
  FailureHotspotRow,
  FleetClientRow,
  ModelUsageRow,
  RolloutRingSummary,
  TelemetrySummary,
  TelemetryTimeseriesPoint,
  TimeWindowPreset,
} from "@/api/contracts";
import { DeltaPill } from "@/components/console/delta-pill";
import { ChartTooltip } from "@/components/reui/chart-tooltip";
import { EmptyState } from "@/components/shared/empty-state";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  formatBucketLabel,
  formatCompactNumber,
  formatCurrency,
  formatLatencyMs,
  formatPercent,
} from "@/lib/format";
import {
  type AttentionItem,
  computePctDelta,
  computePointDelta,
  type EnrichedTeamRow,
  projectMonthlySpend,
} from "@/lib/org-metrics";
import { cn } from "@/lib/utils";

interface OverviewPageProps {
  summary: TelemetrySummary | null;
  previousSummary: TelemetrySummary | null;
  timeseries: TelemetryTimeseriesPoint[];
  teams: EnrichedTeamRow[];
  models: ModelUsageRow[];
  clients: FleetClientRow[];
  rollouts: RolloutRingSummary[];
  failures: FailureHotspotRow[];
  budgets: ConsoleBudgetsConfig;
  attentionItems: AttentionItem[];
  window: TimeWindowPreset;
  isLoading: boolean;
  onNavigate: (
    page: ConsolePageId,
    filters?: { orgUnit?: string; errorCode?: string },
  ) => void;
  onSelectTeam: (orgUnit: string) => void;
}

const CHART_COLORS = [
  "var(--chart-1)",
  "var(--chart-2)",
  "var(--chart-3)",
  "var(--chart-4)",
  "var(--chart-5)",
];

type TrendMetric = "spend" | "success" | "tokens";

export function OverviewPage({
  summary,
  previousSummary,
  timeseries,
  teams,
  models,
  clients,
  rollouts,
  budgets,
  attentionItems,
  window,
  isLoading,
  onNavigate,
  onSelectTeam,
}: OverviewPageProps) {
  const { t } = useLingui();
  const [trendMetric, setTrendMetric] = useState<TrendMetric>("spend");

  const licensedSeats = useMemo(() => {
    if (budgets.org_licensed_seats > 0) return budgets.org_licensed_seats;
    const sum = teams.reduce((acc, row) => acc + row.licensed_seats, 0);
    return Math.max(sum, summary?.active_seats ?? 0);
  }, [budgets.org_licensed_seats, teams, summary?.active_seats]);

  const activeSeats = summary?.active_seats ?? 0;
  const adoptionPct =
    licensedSeats > 0 ? Math.min(100, (activeSeats / licensedSeats) * 100) : 0;
  const activeTicks = Math.round((adoptionPct / 100) * 24);

  const orgBudget = useMemo(() => {
    if (budgets.org_monthly_budget_usd > 0) return budgets.org_monthly_budget_usd;
    return teams.reduce((acc, row) => acc + row.monthly_budget_usd, 0);
  }, [budgets.org_monthly_budget_usd, teams]);

  const currentSpend = summary?.estimated_cost_usd ?? 0;
  const projectedSpend = projectMonthlySpend(currentSpend, window);
  const budgetUsedPct =
    orgBudget > 0 ? Math.min(100, (currentSpend / orgBudget) * 100) : 0;
  const budgetOver = orgBudget > 0 && currentSpend > orgBudget;

  const budgetDonutData = useMemo(() => {
    if (orgBudget <= 0) {
      return [{ name: t`Spend`, value: Math.max(currentSpend, 0.01), fill: "var(--chart-1)" }];
    }
    const used = Math.min(currentSpend, orgBudget);
    const remaining = Math.max(0, orgBudget - used);
    return [
      {
        name: t`Used`,
        value: used,
        fill: budgetOver
          ? "var(--status-error)"
          : budgetUsedPct >= 85
            ? "var(--status-warn)"
            : "var(--chart-1)",
      },
      { name: t`Remaining`, value: remaining, fill: "var(--muted)" },
    ];
  }, [currentSpend, orgBudget, budgetOver, budgetUsedPct, t]);

  const modelMix = useMemo(() => {
    const byModel = new Map<
      string,
      { model_id: string; provider_id: string; cost: number; cacheRead: number; input: number }
    >();
    for (const m of models) {
      const key = `${m.provider_id}/${m.model_id}`;
      const acc = byModel.get(key) ?? {
        model_id: m.model_id,
        provider_id: m.provider_id,
        cost: 0,
        cacheRead: 0,
        input: 0,
      };
      acc.cost += m.estimated_cost_usd;
      acc.cacheRead += m.cache_read_tokens;
      acc.input += m.input_tokens;
      byModel.set(key, acc);
    }
    const sorted = Array.from(byModel.values()).sort((a, b) => b.cost - a.cost);
    const total = sorted.reduce((acc, item) => acc + item.cost, 0);
    return sorted.slice(0, 5).map((item, idx) => ({
      ...item,
      share: total > 0 ? item.cost / total : 0,
      cacheRatio:
        item.input + item.cacheRead > 0
          ? item.cacheRead / (item.input + item.cacheRead)
          : 0,
      fill: CHART_COLORS[idx % CHART_COLORS.length],
    }));
  }, [models]);

  const trendData = useMemo(
    () =>
      timeseries.map((pt) => {
        const successRate =
          pt.turns > 0 ? ((pt.turns - pt.failed_turns) / pt.turns) * 100 : 100;
        return {
          label: formatBucketLabel(pt.bucket_start, window),
          spend: Number(pt.estimated_cost_usd.toFixed(4)),
          success: Number(successRate.toFixed(1)),
          tokens: pt.input_tokens + pt.output_tokens + pt.cache_read_tokens,
        };
      }),
    [timeseries, window],
  );

  const fleetCounts = useMemo(() => {
    let healthy = 0;
    let degraded = 0;
    let drift = 0;
    for (const c of clients) {
      const bad =
        c.sandbox_posture !== "healthy" ||
        c.clio_core_posture !== "healthy" ||
        c.provenance_queue_posture !== "healthy";
      if (bad) degraded += 1;
      else healthy += 1;
      if (c.policy_drift) drift += 1;
    }
    return { total: clients.length, healthy, degraded, drift };
  }, [clients]);

  const seatsDelta = computePctDelta(activeSeats, previousSummary?.active_seats);
  const spendDelta = computePctDelta(
    currentSpend,
    previousSummary?.estimated_cost_usd,
  );
  const successDelta = computePointDelta(
    summary?.success_rate ?? 0,
    previousSummary?.success_rate,
  );

  const maxTeamSpend = useMemo(
    () => Math.max(...teams.map((row) => row.estimated_cost_usd), 0.01),
    [teams],
  );

  if (isLoading && !summary) {
    return (
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <Skeleton className="h-48 lg:col-span-4" />
        <Skeleton className="h-48 lg:col-span-4" />
        <Skeleton className="h-48 lg:col-span-4" />
        <Skeleton className="h-72 lg:col-span-7" />
        <Skeleton className="h-72 lg:col-span-5" />
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-5">
      {/* Row 1: 3 dense executive Bento cards */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Card 1: Seat adoption with segmented tick bar */}
        <Card className="lg:col-span-4">
          <CardHeader className="pb-2">
            <div className="flex items-start justify-between gap-2">
              <CardTitle className="text-meta font-medium text-muted-foreground">
                {t`Seat adoption`}
              </CardTitle>
              <DeltaPill
                value={seatsDelta}
                hint={t`Change in active seats compared to the previous period`}
              />
            </div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="text-2xl font-semibold tracking-tight tabular-nums text-foreground">
                {activeSeats}
              </span>
              <span className="text-ui text-muted-foreground tabular-nums">
                / {licensedSeats} {t`licensed`}
              </span>
              <span className="ml-auto text-meta font-medium tabular-nums text-foreground">
                {Math.round(adoptionPct)}%
              </span>
            </div>
          </CardHeader>
          <CardContent className="space-y-3">
            {/* 24-tick segmented adoption bar */}
            <div
              className="grid grid-cols-24 gap-1 h-7 items-end"
              aria-hidden="true"
            >
              {Array.from({ length: 24 }, (_, idx) => (
                <span
                  key={idx}
                  className={cn(
                    "h-full rounded-[2px] transition-colors",
                    idx < activeTicks ? "bg-chart-1" : "bg-muted",
                  )}
                />
              ))}
            </div>
            <div className="flex items-center justify-between text-caption text-muted-foreground">
              <span>
                {plural(teams.length, {
                  one: "# active team",
                  other: "# active teams",
                })}
              </span>
              <button
                type="button"
                onClick={() => onNavigate("teams")}
                className="inline-flex cursor-pointer items-center gap-1 font-medium text-foreground hover:text-primary"
              >
                <span>{t`View teams`}</span>
                <ArrowRight className="size-3" aria-hidden="true" />
              </button>
            </div>
          </CardContent>
        </Card>

        {/* Card 2: Spend vs budget with Donut + 30d forecast */}
        <Card className="lg:col-span-4">
          <CardHeader className="pb-2">
            <div className="flex items-start justify-between gap-2">
              <CardTitle className="text-meta font-medium text-muted-foreground">
                {t`Spend vs monthly budget`}
              </CardTitle>
              <DeltaPill
                value={spendDelta}
                invertGood={true}
                hint={t`Change in estimated spend compared to the previous period`}
              />
            </div>
          </CardHeader>
          <CardContent className="flex items-center gap-4">
            <div className="relative h-24 w-24 shrink-0">
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie
                    data={budgetDonutData}
                    dataKey="value"
                    innerRadius={30}
                    outerRadius={42}
                    startAngle={90}
                    endAngle={-270}
                    stroke="none"
                  >
                    {budgetDonutData.map((entry, idx) => (
                      <Cell key={idx} fill={entry.fill} />
                    ))}
                  </Pie>
                </PieChart>
              </ResponsiveContainer>
              <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
                <span className="text-caption font-semibold tabular-nums text-foreground">
                  {orgBudget > 0 ? `${Math.round(budgetUsedPct)}%` : "—"}
                </span>
              </div>
            </div>
            <div className="min-w-0 flex-1 space-y-1.5">
              <div className="text-2xl font-semibold tracking-tight tabular-nums text-foreground">
                {formatCurrency(currentSpend)}
              </div>
              <div className="text-caption text-muted-foreground tabular-nums">
                {orgBudget > 0
                  ? t`Budget: ${formatCurrency(orgBudget)}`
                  : t`No budget cap set`}
              </div>
              <div className="flex items-center justify-between pt-1 text-caption">
                <span className="text-muted-foreground">
                  {t`30d forecast: ${formatCurrency(projectedSpend)}`}
                </span>
              </div>
            </div>
          </CardContent>
        </Card>

        {/* Card 3: Success rate & P95 latency */}
        <Card className="lg:col-span-4">
          <CardHeader className="pb-2">
            <div className="flex items-start justify-between gap-2">
              <CardTitle className="text-meta font-medium text-muted-foreground">
                {t`Turn success & latency`}
              </CardTitle>
              <DeltaPill
                value={successDelta}
                suffix=" pts"
                hint={t`Percentage-point change in turn success rate vs previous period`}
              />
            </div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="text-2xl font-semibold tracking-tight tabular-nums text-foreground">
                {summary ? formatPercent(summary.success_rate) : "—"}
              </span>
              <span className="text-ui text-muted-foreground tabular-nums">
                {summary
                  ? plural(summary.total_turns, {
                      one: "# turn",
                      other: "# turns",
                    })
                  : ""}
              </span>
            </div>
          </CardHeader>
          <CardContent className="space-y-3">
            {/* Multi-segment success bar */}
            <div className="flex h-2.5 w-full overflow-hidden rounded-full bg-muted">
              <div
                className="bg-status-ok transition-all"
                style={{
                  width: `${summary && summary.total_turns > 0 ? (summary.successful_turns / summary.total_turns) * 100 : 100}%`,
                }}
              />
              <div
                className="bg-status-error transition-all"
                style={{
                  width: `${summary && summary.total_turns > 0 ? (summary.failed_turns / summary.total_turns) * 100 : 0}%`,
                }}
              />
            </div>
            <div className="grid grid-cols-3 gap-2 text-caption">
              <div>
                <div className="text-muted-foreground">{t`Failed turns`}</div>
                <div className="font-semibold tabular-nums text-foreground">
                  {summary?.failed_turns ?? 0}
                </div>
              </div>
              <div>
                <div className="text-muted-foreground">{t`P50 latency`}</div>
                <div className="font-semibold tabular-nums text-foreground">
                  {summary ? formatLatencyMs(summary.turn_latency_p50_ms) : "—"}
                </div>
              </div>
              <div>
                <div className="text-muted-foreground">{t`P95 latency`}</div>
                <div className="font-semibold tabular-nums text-foreground">
                  {summary ? formatLatencyMs(summary.turn_latency_p95_ms) : "—"}
                </div>
              </div>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Row 2: Main trend chart (7 cols) + Needs attention list (5 cols) */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <Card className="lg:col-span-7">
          <CardHeader className="pb-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CardTitle className="text-heading font-semibold text-foreground">
                {trendMetric === "spend"
                  ? t`Estimated spend over time`
                  : trendMetric === "success"
                    ? t`Turn success rate over time`
                    : t`Token volume over time`}
              </CardTitle>
              <div
                role="group"
                aria-label={t`Trend metric`}
                className="inline-flex rounded-md border border-border bg-muted/40 p-0.5"
              >
                {(
                  [
                    { id: "spend", label: t`Spend` },
                    { id: "success", label: t`Success` },
                    { id: "tokens", label: t`Tokens` },
                  ] as const
                ).map((tab) => (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => setTrendMetric(tab.id)}
                    aria-pressed={trendMetric === tab.id}
                    className={cn(
                      "cursor-pointer rounded px-2 py-0.5 text-caption font-medium transition-colors",
                      trendMetric === tab.id
                        ? "bg-card text-foreground shadow-xs"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>
            </div>
          </CardHeader>
          <CardContent>
            {trendData.length === 0 ? (
              <EmptyState
                heading={t`No timeseries data yet`}
                description={t`Once OTLP signals arrive, daily spend and reliability trends appear here.`}
              />
            ) : (
              <div className="h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart
                    data={trendData}
                    margin={{ top: 8, right: 12, left: 0, bottom: 0 }}
                  >
                    <defs>
                      <linearGradient id="overviewTrendFill" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor="var(--chart-1)" stopOpacity={0.28} />
                        <stop offset="95%" stopColor="var(--chart-1)" stopOpacity={0.02} />
                      </linearGradient>
                    </defs>
                    <CartesianGrid
                      strokeDasharray="3 3"
                      stroke="var(--border)"
                      vertical={false}
                    />
                    <XAxis
                      dataKey="label"
                      tick={{ fontSize: 11, fill: "var(--muted-foreground)" }}
                      tickLine={false}
                      axisLine={false}
                    />
                    <YAxis
                      tick={{ fontSize: 11, fill: "var(--muted-foreground)" }}
                      tickLine={false}
                      axisLine={false}
                      width={52}
                      domain={trendMetric === "success" ? [0, 100] : ["auto", "auto"]}
                      tickFormatter={(v: number) =>
                        trendMetric === "spend"
                          ? formatCurrency(v)
                          : trendMetric === "success"
                            ? `${v}%`
                            : formatCompactNumber(v)
                      }
                    />
                    <RechartsTooltip
                      content={
                        <ChartTooltip
                          valueFormatter={(val) =>
                            trendMetric === "spend"
                              ? formatCurrency(val)
                              : trendMetric === "success"
                                ? `${val.toFixed(1)}%`
                                : formatCompactNumber(val)
                          }
                        />
                      }
                    />
                    <Area
                      type="monotone"
                      dataKey={trendMetric}
                      name={
                        trendMetric === "spend"
                          ? t`Estimated spend`
                          : trendMetric === "success"
                            ? t`Success rate`
                            : t`Total tokens`
                      }
                      stroke="var(--chart-1)"
                      strokeWidth={2}
                      fill="url(#overviewTrendFill)"
                    />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            )}
          </CardContent>
        </Card>

        {/* Needs attention actionable list */}
        <Card className="lg:col-span-5">
          <CardHeader className="pb-2">
            <div className="flex items-center justify-between gap-2">
              <CardTitle className="text-heading font-semibold text-foreground">
                {t`Needs attention`}
              </CardTitle>
              <span className="rounded-full bg-muted px-2 py-0.5 text-caption font-medium tabular-nums text-muted-foreground">
                {attentionItems.length}
              </span>
            </div>
          </CardHeader>
          <CardContent>
            {attentionItems.length === 0 ? (
              <div className="flex flex-col items-center justify-center gap-2 py-10 text-center">
                <CheckCircle2 className="size-7 text-status-ok" aria-hidden="true" />
                <div className="text-meta font-medium text-foreground">
                  {t`All teams and hosts within thresholds`}
                </div>
                <p className="text-caption text-muted-foreground max-w-xs">
                  {t`No budget overruns, failure spikes, degraded hosts, or policy drift detected in this window.`}
                </p>
              </div>
            ) : (
              <ul className="divide-y divide-border/70">
                {attentionItems.slice(0, 6).map((item) => (
                  <li
                    key={item.id}
                    className="flex items-center justify-between gap-3 py-2.5 first:pt-0 last:pb-0"
                  >
                    <div className="flex items-start gap-2.5 min-w-0">
                      {item.severity === "critical" ? (
                        <ShieldAlert
                          className="mt-0.5 size-4 shrink-0 text-status-error"
                          aria-hidden="true"
                        />
                      ) : (
                        <AlertTriangle
                          className="mt-0.5 size-4 shrink-0 text-status-warn"
                          aria-hidden="true"
                        />
                      )}
                      <div className="min-w-0">
                        <div className="text-ui font-medium text-foreground truncate">
                          {item.title}
                        </div>
                        <div className="text-caption text-muted-foreground truncate">
                          {item.detail}
                        </div>
                      </div>
                    </div>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="shrink-0"
                      onClick={() =>
                        onNavigate(item.targetPage, {
                          orgUnit: item.filterOrgUnit,
                          errorCode: item.filterErrorCode,
                        })
                      }
                    >
                      {item.actionKind === "review" ? t`Review` : t`Inspect`}
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>

      {/* Row 3: Model mix donut (4 cols) + Top teams ranked bars (4 cols) + Fleet posture (4 cols) */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Model mix */}
        <Card className="lg:col-span-4">
          <CardHeader className="pb-2">
            <div className="flex items-center justify-between gap-2">
              <CardTitle className="text-heading font-semibold text-foreground">
                {t`Top models by spend`}
              </CardTitle>
              <button
                type="button"
                onClick={() => onNavigate("models")}
                className="cursor-pointer text-caption font-medium text-muted-foreground hover:text-foreground"
              >
                {t`All models`}
              </button>
            </div>
          </CardHeader>
          <CardContent className="space-y-3">
            {modelMix.length === 0 ? (
              <EmptyState
                heading={t`No model calls yet`}
                description={t`Model spend breakdown appears once turns complete.`}
              />
            ) : (
              <>
                <div className="h-36 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <PieChart>
                      <Pie
                        data={modelMix}
                        dataKey="cost"
                        nameKey="model_id"
                        innerRadius={38}
                        outerRadius={58}
                        paddingAngle={2}
                        stroke="none"
                      >
                        {modelMix.map((entry, idx) => (
                          <Cell key={idx} fill={entry.fill} />
                        ))}
                      </Pie>
                      <RechartsTooltip
                        content={
                          <ChartTooltip
                            valueFormatter={(v) => formatCurrency(v)}
                          />
                        }
                      />
                    </PieChart>
                  </ResponsiveContainer>
                </div>
                <ul className="space-y-1.5 text-caption">
                  {modelMix.map((m) => (
                    <li
                      key={`${m.provider_id}-${m.model_id}`}
                      className="flex items-center justify-between gap-2"
                    >
                      <span className="flex items-center gap-2 min-w-0">
                        <span
                          className="size-2.5 rounded-sm shrink-0"
                          style={{ backgroundColor: m.fill }}
                        />
                        <span className="truncate font-medium text-foreground">
                          {m.model_id}
                        </span>
                      </span>
                      <span className="tabular-nums text-muted-foreground shrink-0">
                        {formatCurrency(m.cost)} ({Math.round(m.share * 100)}%)
                      </span>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </CardContent>
        </Card>

        {/* Top teams ranked bars */}
        <Card className="lg:col-span-4">
          <CardHeader className="pb-2">
            <div className="flex items-center justify-between gap-2">
              <CardTitle className="text-heading font-semibold text-foreground">
                {t`Top teams by spend`}
              </CardTitle>
              <button
                type="button"
                onClick={() => onNavigate("teams")}
                className="cursor-pointer text-caption font-medium text-muted-foreground hover:text-foreground"
              >
                {t`All teams`}
              </button>
            </div>
          </CardHeader>
          <CardContent>
            {teams.length === 0 ? (
              <EmptyState
                heading={t`No teams reporting`}
                description={t`Team cohorts appear once OTLP resource attributes include org_unit.`}
              />
            ) : (
              <ul className="space-y-3">
                {teams.slice(0, 6).map((team) => {
                  const barPct = Math.max(
                    4,
                    (team.estimated_cost_usd / maxTeamSpend) * 100,
                  );
                  const over =
                    team.budget_utilization_pct !== null &&
                    team.budget_utilization_pct >= 100;
                  return (
                    <li key={team.org_unit}>
                      <button
                        type="button"
                        onClick={() => onSelectTeam(team.org_unit)}
                        className="group w-full cursor-pointer text-left space-y-1"
                      >
                        <div className="flex items-center justify-between gap-2 text-caption">
                          <span className="font-medium text-foreground group-hover:text-primary truncate">
                            {team.org_unit}
                          </span>
                          <span className="tabular-nums text-muted-foreground shrink-0">
                            {formatCurrency(team.estimated_cost_usd)}
                          </span>
                        </div>
                        <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                          <div
                            className={cn(
                              "h-full rounded-full transition-all",
                              over ? "bg-status-error" : "bg-chart-2",
                            )}
                            style={{ width: `${barPct}%` }}
                          />
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </CardContent>
        </Card>

        {/* Fleet posture & rollout summary */}
        <Card className="lg:col-span-4">
          <CardHeader className="pb-2">
            <div className="flex items-center justify-between gap-2">
              <CardTitle className="text-heading font-semibold text-foreground">
                {t`Fleet posture & rings`}
              </CardTitle>
              <button
                type="button"
                onClick={() => onNavigate("fleet")}
                className="cursor-pointer text-caption font-medium text-muted-foreground hover:text-foreground"
              >
                {t`Inspect fleet`}
              </button>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex items-baseline justify-between">
              <span className="text-2xl font-semibold tabular-nums text-foreground">
                {fleetCounts.healthy} / {fleetCounts.total}
              </span>
              <span className="text-caption text-muted-foreground">
                {t`healthy hosts`}
              </span>
            </div>
            <div className="flex h-2.5 w-full overflow-hidden rounded-full bg-muted">
              <div
                className="bg-status-ok"
                style={{
                  width: `${fleetCounts.total > 0 ? (fleetCounts.healthy / fleetCounts.total) * 100 : 100}%`,
                }}
              />
              <div
                className="bg-status-warn"
                style={{
                  width: `${fleetCounts.total > 0 ? (fleetCounts.degraded / fleetCounts.total) * 100 : 0}%`,
                }}
              />
            </div>
            <dl className="grid grid-cols-2 gap-2 text-caption">
              <div className="rounded-md border border-border p-2">
                <dt className="text-muted-foreground">{t`Degraded hosts`}</dt>
                <dd className="mt-0.5 text-meta font-semibold tabular-nums text-foreground">
                  {fleetCounts.degraded}
                </dd>
              </div>
              <div className="rounded-md border border-border p-2">
                <dt className="text-muted-foreground">{t`Policy drift`}</dt>
                <dd className="mt-0.5 text-meta font-semibold tabular-nums text-foreground">
                  {fleetCounts.drift}
                </dd>
              </div>
            </dl>
            {rollouts.length > 0 ? (
              <div className="space-y-1.5">
                {rollouts.slice(0, 3).map((r) => (
                  <div
                    key={`${r.rollout_ring}-${r.client_version}`}
                    className="flex items-center justify-between text-caption"
                  >
                    <span className="capitalize text-foreground font-medium">
                      {r.rollout_ring} ({r.client_version})
                    </span>
                    <span className="tabular-nums text-muted-foreground">
                      {plural(r.active_seats, {
                        one: "# seat",
                        other: "# seats",
                      })}
                    </span>
                  </div>
                ))}
              </div>
            ) : null}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
