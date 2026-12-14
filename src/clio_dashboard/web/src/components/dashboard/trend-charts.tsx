import { useState } from "react";
import { Trans, useLingui } from "@lingui/react/macro";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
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

  const isSparse = chartData.length <= 2;

  const totals = points.reduce(
    (acc, pt) => {
      acc.input += pt.input_tokens;
      acc.cache += pt.cache_read_tokens;
      acc.output += pt.output_tokens;
      acc.reasoning += pt.reasoning_tokens;
      return acc;
    },
    { input: 0, cache: 0, output: 0, reasoning: 0 },
  );
  const totalTokenSum =
    totals.input + totals.cache + totals.output + totals.reasoning;
  const pct = (v: number) =>
    totalTokenSum > 0 ? Math.max(0, (v / totalTokenSum) * 100) : 0;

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
        <FramePanel className="flex flex-col gap-3">
          {isLoading ? (
            <Skeleton className="h-[220px] w-full" />
          ) : chartData.length === 0 ? (
            <EmptyState
              heading={t`No activity in this window`}
              description={t`Run a session or widen the time range to populate token and spend trends.`}
              className="py-8"
            />
          ) : usageMode === "tokens" ? (
            <>
              <ChartContainer
                config={tokenChartConfig}
                className="aspect-auto h-[220px] w-full"
              >
                {isSparse ? (
                  <BarChart
                    data={chartData}
                    margin={{ top: 8, right: 8, left: 0, bottom: 0 }}
                  >
                    <CartesianGrid vertical={false} strokeDasharray="3 3" />
                    <XAxis
                      dataKey="label"
                      tickLine={false}
                      axisLine={false}
                      tickMargin={8}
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
                    <Bar
                      dataKey="input_tokens"
                      stackId="tokens"
                      fill="var(--chart-1)"
                      radius={[0, 0, 0, 0]}
                      maxBarSize={56}
                    />
                    <Bar
                      dataKey="cache_read_tokens"
                      stackId="tokens"
                      fill="var(--chart-4)"
                      radius={[0, 0, 0, 0]}
                      maxBarSize={56}
                    />
                    <Bar
                      dataKey="output_tokens"
                      stackId="tokens"
                      fill="var(--chart-2)"
                      radius={[4, 4, 0, 0]}
                      maxBarSize={56}
                    />
                    <Bar
                      dataKey="reasoning_tokens"
                      stackId="tokens"
                      fill="var(--chart-5)"
                      radius={[4, 4, 0, 0]}
                      maxBarSize={56}
                    />
                  </BarChart>
                ) : (
                  <AreaChart
                    data={chartData}
                    margin={{ top: 8, right: 8, left: 0, bottom: 0 }}
                  >
                    <defs>
                      <linearGradient id="fillInput" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor="var(--chart-1)" stopOpacity={0.38} />
                        <stop offset="95%" stopColor="var(--chart-1)" stopOpacity={0.04} />
                      </linearGradient>
                      <linearGradient id="fillCache" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor="var(--chart-4)" stopOpacity={0.35} />
                        <stop offset="95%" stopColor="var(--chart-4)" stopOpacity={0.04} />
                      </linearGradient>
                      <linearGradient id="fillOutput" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor="var(--chart-2)" stopOpacity={0.38} />
                        <stop offset="95%" stopColor="var(--chart-2)" stopOpacity={0.04} />
                      </linearGradient>
                    </defs>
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
                      fill="url(#fillInput)"
                      strokeWidth={2}
                    />
                    <Area
                      type="monotone"
                      dataKey="cache_read_tokens"
                      stackId="tokens"
                      stroke="var(--chart-4)"
                      fill="url(#fillCache)"
                      strokeWidth={2}
                    />
                    <Area
                      type="monotone"
                      dataKey="output_tokens"
                      stackId="tokens"
                      stroke="var(--chart-2)"
                      fill="url(#fillOutput)"
                      strokeWidth={2}
                    />
                    <Area
                      type="monotone"
                      dataKey="reasoning_tokens"
                      stackId="tokens"
                      stroke="var(--chart-5)"
                      fill="var(--chart-5)"
                      fillOpacity={0.2}
                      strokeWidth={1.5}
                    />
                  </AreaChart>
                )}
              </ChartContainer>

              {totalTokenSum > 0 ? (
                <div className="flex flex-col gap-1.5 border-t border-border pt-2.5">
                  <div
                    className="flex h-2 w-full overflow-hidden rounded-full bg-secondary"
                    aria-hidden="true"
                  >
                    <div
                      style={{
                        width: `${pct(totals.input)}%`,
                        backgroundColor: "var(--chart-1)",
                      }}
                    />
                    <div
                      style={{
                        width: `${pct(totals.cache)}%`,
                        backgroundColor: "var(--chart-4)",
                      }}
                    />
                    <div
                      style={{
                        width: `${pct(totals.output)}%`,
                        backgroundColor: "var(--chart-2)",
                      }}
                    />
                    {totals.reasoning > 0 ? (
                      <div
                        style={{
                          width: `${pct(totals.reasoning)}%`,
                          backgroundColor: "var(--chart-5)",
                        }}
                      />
                    ) : null}
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 text-caption text-muted-foreground tabular-nums">
                    <span>
                      {t`Input ${formatCompact(totals.input, locale)}`}
                    </span>
                    <span>
                      {t`Cache reads ${formatCompact(totals.cache, locale)}`}
                    </span>
                    <span>
                      {t`Output ${formatCompact(totals.output, locale)}`}
                    </span>
                  </div>
                </div>
              ) : null}
            </>
          ) : (
            <ChartContainer
              config={tokenChartConfig}
              className="aspect-auto h-[220px] w-full"
            >
              {isSparse ? (
                <BarChart
                  data={chartData}
                  margin={{ top: 8, right: 8, left: 0, bottom: 0 }}
                >
                  <CartesianGrid vertical={false} strokeDasharray="3 3" />
                  <XAxis
                    dataKey="label"
                    tickLine={false}
                    axisLine={false}
                    tickMargin={8}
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
                  <Bar
                    dataKey="estimated_cost_usd"
                    fill="var(--chart-1)"
                    radius={[5, 5, 0, 0]}
                    maxBarSize={56}
                  />
                </BarChart>
              ) : (
                <AreaChart
                  data={chartData}
                  margin={{ top: 8, right: 8, left: 0, bottom: 0 }}
                >
                  <defs>
                    <linearGradient id="fillSpend" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor="var(--chart-1)" stopOpacity={0.38} />
                      <stop offset="95%" stopColor="var(--chart-1)" stopOpacity={0.04} />
                    </linearGradient>
                  </defs>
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
                    fill="url(#fillSpend)"
                    strokeWidth={2}
                  />
                </AreaChart>
              )}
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
              {isSparse ? (
                <BarChart
                  data={chartData}
                  margin={{ top: 8, right: 8, left: 0, bottom: 0 }}
                >
                  <CartesianGrid vertical={false} strokeDasharray="3 3" />
                  <XAxis
                    dataKey="label"
                    tickLine={false}
                    axisLine={false}
                    tickMargin={8}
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
                    yAxisId="latency"
                    dataKey="turn_latency_p50_ms"
                    fill="var(--chart-1)"
                    radius={[5, 5, 0, 0]}
                    maxBarSize={36}
                  />
                  <Bar
                    yAxisId="latency"
                    dataKey="turn_latency_p95_ms"
                    fill="var(--chart-2)"
                    radius={[5, 5, 0, 0]}
                    maxBarSize={36}
                  />
                  <Bar
                    yAxisId="errors"
                    dataKey="error_count"
                    fill="var(--chart-3)"
                    fillOpacity={0.75}
                    radius={[5, 5, 0, 0]}
                    maxBarSize={24}
                  />
                </BarChart>
              ) : (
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
                    dot={{ r: 3 }}
                  />
                  <Line
                    yAxisId="latency"
                    type="monotone"
                    dataKey="turn_latency_p95_ms"
                    stroke="var(--chart-2)"
                    strokeWidth={2}
                    strokeDasharray="4 3"
                    dot={{ r: 3 }}
                  />
                </ComposedChart>
              )}
            </ChartContainer>
          )}
        </FramePanel>
      </Frame>
    </div>
  );
}
