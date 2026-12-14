import { useState } from "react";
import { Trans, useLingui } from "@lingui/react/macro";
import {
  Area,
  AreaChart,
  Bar,
  CartesianGrid,
  ComposedChart,
  Line,
  XAxis,
  YAxis,
} from "recharts";
import type {
  TelemetryTimeseriesPoint,
  TimeWindowPreset,
} from "@/api/contracts";
import {
  formatCompact,
  formatDurationMs,
  formatInt,
  formatShortBucket,
  formatUsd,
} from "@/api/format";
import {
  Frame,
  FrameHeader,
  FramePanel,
  FrameTitle,
} from "@/components/reui/frame";
import { EmptyState } from "@/components/shared/empty-state";
import {
  type ChartConfig,
  ChartContainer,
  ChartLegend,
  ChartLegendContent,
  ChartTooltip,
  ChartTooltipContent,
} from "@/components/ui/chart";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

interface TrendChartsProps {
  points: TelemetryTimeseriesPoint[];
  isLoading: boolean;
  locale: string;
  windowPreset: TimeWindowPreset;
}

export function TrendCharts({
  points,
  isLoading,
  locale,
  windowPreset,
}: TrendChartsProps) {
  const { t } = useLingui();
  const [usageMode, setUsageMode] = useState<"tokens" | "cost">("tokens");
  const is24h = windowPreset === "24h";

  const tokenChartConfig: ChartConfig = {
    input_tokens: {
      label: t`Input tokens`,
      color: "var(--chart-1)",
    },
    cache_read_tokens: {
      label: t`Cache reads`,
      color: "var(--chart-4)",
    },
    output_tokens: {
      label: t`Output tokens`,
      color: "var(--chart-2)",
    },
    reasoning_tokens: {
      label: t`Reasoning`,
      color: "var(--chart-5)",
    },
    estimated_cost_usd: {
      label: t`Estimated spend`,
      color: "var(--chart-1)",
    },
  };

  const latencyChartConfig: ChartConfig = {
    turn_latency_p50_ms: {
      label: t`P50 latency`,
      color: "var(--chart-1)",
    },
    turn_latency_p95_ms: {
      label: t`P95 latency`,
      color: "var(--chart-2)",
    },
    error_count: {
      label: t`Errors`,
      color: "var(--chart-3)",
    },
  };

  const chartData = points.map((pt) => ({
    ...pt,
    label: formatShortBucket(pt.bucket_start, locale, is24h),
  }));

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      {/* Chart 1: Tokens / Spend trend */}
      <Frame spacing="sm">
        <FrameHeader className="flex-row items-center justify-between gap-2">
          <FrameTitle className="text-h3 font-heading font-medium text-foreground truncate">
            {usageMode === "tokens" ? (
              <Trans>Token volume over time</Trans>
            ) : (
              <Trans>Estimated spend over time</Trans>
            )}
          </FrameTitle>
          <div className="inline-flex items-center rounded-sm border border-border bg-secondary p-0.5 shrink-0">
            <button
              type="button"
              onClick={() => setUsageMode("tokens")}
              className={cn(
                "cursor-pointer rounded-sm px-2 py-0.5 text-caption font-medium transition-colors",
                usageMode === "tokens"
                  ? "bg-card text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              <Trans>Tokens</Trans>
            </button>
            <button
              type="button"
              onClick={() => setUsageMode("cost")}
              className={cn(
                "cursor-pointer rounded-sm px-2 py-0.5 text-caption font-medium transition-colors",
                usageMode === "cost"
                  ? "bg-card text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              <Trans>Spend</Trans>
            </button>
          </div>
        </FrameHeader>
        <FramePanel>
          {isLoading ? (
            <Skeleton className="h-[220px] w-full" />
          ) : chartData.length === 0 ? (
            <EmptyState
              heading={t`No activity in this window`}
              description={t`Run a session or widen the time range to populate token and spend trends.`}
              className="py-8"
            />
          ) : usageMode === "tokens" ? (
            <ChartContainer
              config={tokenChartConfig}
              className="aspect-auto h-[220px] w-full"
            >
              <AreaChart
                data={chartData}
                margin={{ top: 8, right: 8, left: 0, bottom: 0 }}
              >
                <CartesianGrid vertical={false} strokeDasharray="3 3" />
                <XAxis
                  dataKey="label"
                  tickLine={false}
                  axisLine={false}
                  tickMargin={8}
                  minTickGap={24}
                />
                <YAxis
                  tickLine={false}
                  axisLine={false}
                  width={48}
                  tickFormatter={(v: number) => formatCompact(v, locale)}
                />
                <ChartTooltip
                  content={
                    <ChartTooltipContent
                      formatter={(value, name) => (
                        <div className="flex w-full items-center justify-between gap-4">
                          <span className="text-muted-foreground">
                            {tokenChartConfig[String(name)]?.label ?? name}
                          </span>
                          <span className="font-mono font-medium tabular-nums text-foreground">
                            {formatInt(Number(value), locale)}
                          </span>
                        </div>
                      )}
                    />
                  }
                />
                <ChartLegend content={<ChartLegendContent />} />
                <Area
                  type="monotone"
                  dataKey="input_tokens"
                  stackId="tokens"
                  stroke="var(--chart-1)"
                  fill="var(--chart-1)"
                  fillOpacity={0.28}
                  strokeWidth={1.75}
                />
                <Area
                  type="monotone"
                  dataKey="cache_read_tokens"
                  stackId="tokens"
                  stroke="var(--chart-4)"
                  fill="var(--chart-4)"
                  fillOpacity={0.24}
                  strokeWidth={1.75}
                />
                <Area
                  type="monotone"
                  dataKey="output_tokens"
                  stackId="tokens"
                  stroke="var(--chart-2)"
                  fill="var(--chart-2)"
                  fillOpacity={0.28}
                  strokeWidth={1.75}
                />
                <Area
                  type="monotone"
                  dataKey="reasoning_tokens"
                  stackId="tokens"
                  stroke="var(--chart-5)"
                  fill="var(--chart-5)"
                  fillOpacity={0.24}
                  strokeWidth={1.5}
                />
              </AreaChart>
            </ChartContainer>
          ) : (
            <ChartContainer
              config={tokenChartConfig}
              className="aspect-auto h-[220px] w-full"
            >
              <AreaChart
                data={chartData}
                margin={{ top: 8, right: 8, left: 0, bottom: 0 }}
              >
                <CartesianGrid vertical={false} strokeDasharray="3 3" />
                <XAxis
                  dataKey="label"
                  tickLine={false}
                  axisLine={false}
                  tickMargin={8}
                  minTickGap={24}
                />
                <YAxis
                  tickLine={false}
                  axisLine={false}
                  width={56}
                  tickFormatter={(v: number) => formatUsd(v, locale)}
                />
                <ChartTooltip
                  content={
                    <ChartTooltipContent
                      formatter={(value) => (
                        <div className="flex w-full items-center justify-between gap-4">
                          <span className="text-muted-foreground">
                            <Trans>Estimated spend</Trans>
                          </span>
                          <span className="font-mono font-medium tabular-nums text-foreground">
                            {formatUsd(Number(value), locale)}
                          </span>
                        </div>
                      )}
                    />
                  }
                />
                <Area
                  type="monotone"
                  dataKey="estimated_cost_usd"
                  stroke="var(--chart-1)"
                  fill="var(--chart-1)"
                  fillOpacity={0.26}
                  strokeWidth={2}
                />
              </AreaChart>
            </ChartContainer>
          )}
        </FramePanel>
      </Frame>

      {/* Chart 2: Turn latency P50/P95 and Error count */}
      <Frame spacing="sm">
        <FrameHeader>
          <FrameTitle className="text-h3 font-heading font-medium text-foreground truncate">
            <Trans>Turn latency and errors over time</Trans>
          </FrameTitle>
        </FrameHeader>
        <FramePanel>
          {isLoading ? (
            <Skeleton className="h-[220px] w-full" />
          ) : chartData.length === 0 ? (
            <EmptyState
              heading={t`No latency samples yet`}
              description={t`Completed turns will appear here with median and P95 latency alongside error counts.`}
              className="py-8"
            />
          ) : (
            <ChartContainer
              config={latencyChartConfig}
              className="aspect-auto h-[220px] w-full"
            >
              <ComposedChart
                data={chartData}
                margin={{ top: 8, right: 8, left: 0, bottom: 0 }}
              >
                <CartesianGrid vertical={false} strokeDasharray="3 3" />
                <XAxis
                  dataKey="label"
                  tickLine={false}
                  axisLine={false}
                  tickMargin={8}
                  minTickGap={24}
                />
                <YAxis
                  yAxisId="latency"
                  tickLine={false}
                  axisLine={false}
                  width={54}
                  tickFormatter={(v: number) => formatDurationMs(v, locale)}
                />
                <YAxis
                  yAxisId="errors"
                  orientation="right"
                  allowDecimals={false}
                  tickLine={false}
                  axisLine={false}
                  width={32}
                />
                <ChartTooltip
                  content={
                    <ChartTooltipContent
                      formatter={(value, name) => {
                        const key = String(name);
                        const formatted =
                          key === "error_count"
                            ? formatInt(Number(value), locale)
                            : formatDurationMs(Number(value), locale);
                        return (
                          <div className="flex w-full items-center justify-between gap-4">
                            <span className="text-muted-foreground">
                              {latencyChartConfig[key]?.label ?? key}
                            </span>
                            <span className="font-mono font-medium tabular-nums text-foreground">
                              {formatted}
                            </span>
                          </div>
                        );
                      }}
                    />
                  }
                />
                <ChartLegend content={<ChartLegendContent />} />
                <Bar
                  yAxisId="errors"
                  dataKey="error_count"
                  fill="var(--chart-3)"
                  fillOpacity={0.55}
                  radius={[3, 3, 0, 0]}
                  maxBarSize={22}
                />
                <Line
                  yAxisId="latency"
                  type="monotone"
                  dataKey="turn_latency_p50_ms"
                  stroke="var(--chart-1)"
                  strokeWidth={2}
                  dot={false}
                />
                <Line
                  yAxisId="latency"
                  type="monotone"
                  dataKey="turn_latency_p95_ms"
                  stroke="var(--chart-2)"
                  strokeWidth={2}
                  strokeDasharray="4 3"
                  dot={false}
                />
              </ComposedChart>
            </ChartContainer>
          )}
        </FramePanel>
      </Frame>
    </div>
  );
}
