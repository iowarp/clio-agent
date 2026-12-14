import { Trans, useLingui } from "@lingui/react/macro";
import { Activity, Coins, Gauge, ShieldCheck } from "lucide-react";
import type {
  TelemetryScope,
  TelemetrySummary,
  TelemetryTimeseriesPoint,
} from "@/api/contracts";
import {
  formatCompact,
  formatDurationMs,
  formatInt,
  formatPercent,
  formatUsd,
} from "@/api/format";
import { StatusIndicator } from "@/components/shared/status-indicator";
import { Skeleton } from "@/components/ui/skeleton";

interface KpiStripProps {
  scope: TelemetryScope;
  summary?: TelemetrySummary;
  points?: TelemetryTimeseriesPoint[];
  isLoading: boolean;
  locale: string;
}

function MiniSparkline({ values, colorVar }: { values: number[]; colorVar: string }) {
  if (values.length === 0) return null;
  const max = Math.max(...values, 1);
  if (values.length === 1) {
    return (
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-secondary">
        <div
          className="h-full rounded-full transition-all"
          style={{ width: "100%", backgroundColor: colorVar }}
        />
      </div>
    );
  }
  const width = 120;
  const height = 22;
  const step = width / Math.max(values.length - 1, 1);
  const pts = values
    .map((v, i) => {
      const x = i * step;
      const y = height - 2 - (v / max) * (height - 4);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="h-5 w-full overflow-visible"
      aria-hidden="true"
    >
      <polyline
        fill="none"
        stroke={colorVar}
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        points={pts}
      />
    </svg>
  );
}

export function KpiStrip({
  scope,
  summary,
  points = [],
  isLoading,
  locale,
}: KpiStripProps) {
  const { t } = useLingui();

  const postureLabel = (posture: TelemetrySummary["host_posture"]): string => {
    switch (posture) {
      case "healthy":
        return t`Healthy`;
      case "degraded":
        return t`Degraded`;
      case "error":
        return t`Error`;
    }
  };

  const cachePct = Math.min(
    100,
    Math.max(0, Math.round((summary?.cache_hit_ratio ?? 0) * 100)),
  );
  const successPct = Math.min(
    100,
    Math.max(0, Math.round((summary?.success_rate ?? 0) * 100)),
  );
  const modelSharePct =
    summary && summary.turn_latency_p50_ms > 0
      ? Math.min(
          100,
          Math.max(
            6,
            Math.round(
              (summary.llm_latency_p50_ms / summary.turn_latency_p50_ms) * 100,
            ),
          ),
        )
      : 0;

  const successColorVar =
    !summary || summary.host_posture === "healthy"
      ? "var(--chart-1)"
      : summary.host_posture === "degraded"
        ? "var(--chart-2)"
        : "var(--chart-3)";

  const turnSeries = points.map((p) => p.turns);

  return (
    <section
      aria-label={t`Key operational metrics`}
      className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4"
    >
      {/* KPI 1: Turns & Active Seats */}
      <div className="flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 shadow-xs transition-colors hover:border-primary/35 min-w-0">
        <div className="flex items-center justify-between gap-2 min-w-0">
          <span className="text-label font-medium text-muted-foreground truncate">
            {scope === "organization" ? (
              <Trans>Turns and active seats</Trans>
            ) : (
              <Trans>Turns and sessions</Trans>
            )}
          </span>
          <span
            className="flex size-7 shrink-0 items-center justify-center rounded-md"
            style={{
              color: "var(--chart-1)",
              backgroundColor:
                "color-mix(in srgb, var(--chart-1) 14%, transparent)",
            }}
            aria-hidden="true"
          >
            <Activity className="size-3.5" />
          </span>
        </div>

        <div className="flex flex-col gap-2">
          {isLoading || !summary ? (
            <Skeleton className="h-8 w-24" />
          ) : (
            <span className="text-2xl font-heading font-semibold tracking-tight tabular-nums text-foreground">
              {formatInt(summary.total_turns, locale)}
            </span>
          )}
          <MiniSparkline values={turnSeries} colorVar="var(--chart-1)" />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-caption text-muted-foreground">
          {summary ? (
            <>
              <span className="font-medium text-foreground/80">
                {scope === "organization"
                  ? t`${formatInt(summary.active_seats, locale)} seats`
                  : t`${formatInt(summary.active_sessions, locale)} sessions`}
              </span>
              <span>{t`${formatInt(summary.failed_turns, locale)} failed`}</span>
            </>
          ) : (
            <Skeleton className="h-3.5 w-32" />
          )}
        </div>
      </div>

      {/* KPI 2: Spend, Tokens & Cache Efficiency */}
      <div className="flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 shadow-xs transition-colors hover:border-primary/35 min-w-0">
        <div className="flex items-center justify-between gap-2 min-w-0">
          <span className="text-label font-medium text-muted-foreground truncate">
            <Trans>Estimated spend and tokens</Trans>
          </span>
          <span
            className="flex size-7 shrink-0 items-center justify-center rounded-md"
            style={{
              color: "var(--chart-4)",
              backgroundColor:
                "color-mix(in srgb, var(--chart-4) 14%, transparent)",
            }}
            aria-hidden="true"
          >
            <Coins className="size-3.5" />
          </span>
        </div>

        <div className="flex flex-col gap-2">
          {isLoading || !summary ? (
            <Skeleton className="h-8 w-28" />
          ) : (
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-2xl font-heading font-semibold tracking-tight tabular-nums text-foreground">
                {formatUsd(summary.estimated_cost_usd, locale)}
              </span>
              <span className="text-caption font-medium tabular-nums text-muted-foreground">
                {t`${formatCompact(summary.total_tokens, locale)} tokens`}
              </span>
            </div>
          )}
          <div
            className="h-1.5 w-full overflow-hidden rounded-full bg-secondary"
            aria-hidden="true"
          >
            <div
              className="h-full rounded-full transition-all"
              style={{
                width: `${cachePct}%`,
                backgroundColor: "var(--chart-4)",
              }}
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-caption text-muted-foreground">
          {summary ? (
            <>
              <span className="font-medium text-foreground/80">
                {t`Cache ${formatPercent(summary.cache_hit_ratio, locale)}`}
              </span>
              <span>
                {t`${formatCompact(summary.cache_read_tokens, locale)} cached`}
              </span>
            </>
          ) : (
            <Skeleton className="h-3.5 w-36" />
          )}
        </div>
      </div>

      {/* KPI 3: Turn & Model Latency P50 / P95 */}
      <div className="flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 shadow-xs transition-colors hover:border-primary/35 min-w-0">
        <div className="flex items-center justify-between gap-2 min-w-0">
          <span className="text-label font-medium text-muted-foreground truncate">
            <Trans>Turn latency P50 and P95</Trans>
          </span>
          <span
            className="flex size-7 shrink-0 items-center justify-center rounded-md"
            style={{
              color: "var(--chart-2)",
              backgroundColor:
                "color-mix(in srgb, var(--chart-2) 14%, transparent)",
            }}
            aria-hidden="true"
          >
            <Gauge className="size-3.5" />
          </span>
        </div>

        <div className="flex flex-col gap-2">
          {isLoading || !summary ? (
            <Skeleton className="h-8 w-32" />
          ) : (
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-2xl font-heading font-semibold tracking-tight tabular-nums text-foreground">
                {formatDurationMs(summary.turn_latency_p50_ms, locale)}
              </span>
              <span className="text-caption font-medium tabular-nums text-muted-foreground">
                {t`P95 ${formatDurationMs(summary.turn_latency_p95_ms, locale)}`}
              </span>
            </div>
          )}
          <div
            className="h-1.5 w-full overflow-hidden rounded-full bg-secondary"
            aria-hidden="true"
          >
            <div
              className="h-full rounded-full transition-all"
              style={{
                width: `${modelSharePct}%`,
                backgroundColor: "var(--chart-2)",
              }}
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-caption text-muted-foreground">
          {summary ? (
            <>
              <span className="font-medium text-foreground/80">
                {t`Model P50 ${formatDurationMs(summary.llm_latency_p50_ms, locale)}`}
              </span>
              <span>
                {t`P95 ${formatDurationMs(summary.llm_latency_p95_ms, locale)}`}
              </span>
            </>
          ) : (
            <Skeleton className="h-3.5 w-36" />
          )}
        </div>
      </div>

      {/* KPI 4: Success Rate & Host Posture */}
      <div className="flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 shadow-xs transition-colors hover:border-primary/35 min-w-0">
        <div className="flex items-center justify-between gap-2 min-w-0">
          <span className="text-label font-medium text-muted-foreground truncate">
            <Trans>Success rate and host posture</Trans>
          </span>
          <span
            className="flex size-7 shrink-0 items-center justify-center rounded-md"
            style={{
              color: successColorVar,
              backgroundColor: `color-mix(in srgb, ${successColorVar} 14%, transparent)`,
            }}
            aria-hidden="true"
          >
            <ShieldCheck className="size-3.5" />
          </span>
        </div>

        <div className="flex flex-col gap-2">
          {isLoading || !summary ? (
            <Skeleton className="h-8 w-24" />
          ) : (
            <span className="text-2xl font-heading font-semibold tracking-tight tabular-nums text-foreground">
              {formatPercent(summary.success_rate, locale)}
            </span>
          )}
          <div
            className="h-1.5 w-full overflow-hidden rounded-full bg-secondary"
            aria-hidden="true"
          >
            <div
              className="h-full rounded-full transition-all"
              style={{
                width: `${successPct}%`,
                backgroundColor: successColorVar,
              }}
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-caption text-muted-foreground">
          {summary ? (
            <>
              <StatusIndicator
                tone={summary.host_posture}
                label={postureLabel(summary.host_posture)}
              />
              {summary.degraded_hosts > 0 ? (
                <span>
                  {t`${formatInt(summary.degraded_hosts, locale)} degraded`}
                </span>
              ) : (
                <span>
                  <Trans>All systems nominal</Trans>
                </span>
              )}
            </>
          ) : (
            <Skeleton className="h-3.5 w-28" />
          )}
        </div>
      </div>
    </section>
  );
}
