import { Trans, useLingui } from "@lingui/react/macro";
import type { TelemetryScope, TelemetrySummary } from "@/api/contracts";
import {
  formatCompact,
  formatDurationMs,
  formatInt,
  formatPercent,
  formatUsd,
} from "@/api/format";
import { Frame, FramePanel } from "@/components/reui/frame";
import { StatusIndicator } from "@/components/shared/status-indicator";
import { Skeleton } from "@/components/ui/skeleton";

interface KpiStripProps {
  scope: TelemetryScope;
  summary?: TelemetrySummary;
  isLoading: boolean;
  locale: string;
}

export function KpiStrip({
  scope,
  summary,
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

  return (
    <Frame spacing="sm" className="w-full">
      <FramePanel className="p-0">
        <div className="grid grid-cols-1 divide-y divide-border sm:grid-cols-2 sm:divide-y-0 sm:divide-x lg:grid-cols-4">
          {/* KPI 1: Turns & Active Seats */}
          <div className="flex flex-col gap-1.5 p-4 min-w-0">
            <span className="text-label font-medium text-muted-foreground truncate">
              {scope === "organization" ? (
                <Trans>Turns and active seats</Trans>
              ) : (
                <Trans>Turns and sessions</Trans>
              )}
            </span>
            {isLoading || !summary ? (
              <Skeleton className="h-7 w-28" />
            ) : (
              <span className="text-title font-heading font-semibold tabular-nums text-foreground">
                {formatInt(summary.total_turns, locale)}
              </span>
            )}
            <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-caption text-muted-foreground">
              {summary ? (
                <>
                  <span>
                    {scope === "organization"
                      ? t`${formatInt(summary.active_seats, locale)} seats`
                      : t`${formatInt(summary.active_sessions, locale)} sessions`}
                  </span>
                  <span>
                    {t`${formatInt(summary.failed_turns, locale)} failed`}
                  </span>
                </>
              ) : (
                <Skeleton className="h-3.5 w-32" />
              )}
            </div>
          </div>

          {/* KPI 2: Tokens & Est. Cost */}
          <div className="flex flex-col gap-1.5 p-4 min-w-0 sm:border-t-0">
            <span className="text-label font-medium text-muted-foreground truncate">
              <Trans>Estimated spend and tokens</Trans>
            </span>
            {isLoading || !summary ? (
              <Skeleton className="h-7 w-28" />
            ) : (
              <span className="text-title font-heading font-semibold tabular-nums text-foreground">
                {formatUsd(summary.estimated_cost_usd, locale)}
              </span>
            )}
            <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-caption text-muted-foreground">
              {summary ? (
                <>
                  <span>
                    {t`${formatCompact(summary.total_tokens, locale)} tokens`}
                  </span>
                  <span>
                    {t`Cache ${formatPercent(summary.cache_hit_ratio, locale)}`}
                  </span>
                </>
              ) : (
                <Skeleton className="h-3.5 w-36" />
              )}
            </div>
          </div>

          {/* KPI 3: Turn & LLM Latency P50 / P95 */}
          <div className="flex flex-col gap-1.5 p-4 min-w-0 border-t border-border lg:border-t-0">
            <span className="text-label font-medium text-muted-foreground truncate">
              <Trans>Turn latency P50 and P95</Trans>
            </span>
            {isLoading || !summary ? (
              <Skeleton className="h-7 w-32" />
            ) : (
              <div className="flex items-baseline gap-2">
                <span className="text-title font-heading font-semibold tabular-nums text-foreground">
                  {formatDurationMs(summary.turn_latency_p50_ms, locale)}
                </span>
                <span className="text-meta tabular-nums text-muted-foreground">
                  {t`P95 ${formatDurationMs(summary.turn_latency_p95_ms, locale)}`}
                </span>
              </div>
            )}
            <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-caption text-muted-foreground">
              {summary ? (
                <>
                  <span>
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
          <div className="flex flex-col gap-1.5 p-4 min-w-0 border-t border-border lg:border-t-0">
            <span className="text-label font-medium text-muted-foreground truncate">
              <Trans>Success rate and host posture</Trans>
            </span>
            {isLoading || !summary ? (
              <Skeleton className="h-7 w-24" />
            ) : (
              <span className="text-title font-heading font-semibold tabular-nums text-foreground">
                {formatPercent(summary.success_rate, locale)}
              </span>
            )}
            <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-caption text-muted-foreground">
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
                  ) : null}
                </>
              ) : (
                <Skeleton className="h-3.5 w-28" />
              )}
            </div>
          </div>
        </div>
      </FramePanel>
    </Frame>
  );
}
