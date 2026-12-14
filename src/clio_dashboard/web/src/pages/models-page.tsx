import { useMemo, useState } from "react";
import { useLingui } from "@lingui/react/macro";
import type { ColumnDef } from "@tanstack/react-table";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip as RechartsTooltip,
  XAxis,
  YAxis,
} from "recharts";
import type {
  ModelUsageRow,
  TelemetryTimeseriesPoint,
  TimeWindowPreset,
} from "@/api/contracts";
import { ChartTooltip } from "@/components/reui/chart-tooltip";
import { DataGrid } from "@/components/reui/data-grid";
import { EmptyState } from "@/components/shared/empty-state";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  formatBucketLabel,
  formatCompactNumber,
  formatCurrency,
  formatLatencyMs,
  formatPercent,
} from "@/lib/format";

interface ModelsPageProps {
  models: ModelUsageRow[];
  timeseries: TelemetryTimeseriesPoint[];
  window: TimeWindowPreset;
  isLoading: boolean;
}

export function ModelsPage({
  models,
  timeseries,
  window,
  isLoading,
}: ModelsPageProps) {
  const { t } = useLingui();
  const [providerFilter, setProviderFilter] = useState<string>("");

  const providers = useMemo(
    () => [...new Set(models.map((m) => m.provider_id).filter(Boolean))].sort(),
    [models],
  );

  const filtered = useMemo(
    () =>
      providerFilter
        ? models.filter((m) => m.provider_id === providerFilter)
        : models,
    [models, providerFilter],
  );

  const tokenSeries = useMemo(
    () =>
      timeseries.map((pt) => ({
        label: formatBucketLabel(pt.bucket_start, window),
        input: pt.input_tokens,
        cacheRead: pt.cache_read_tokens,
        output: pt.output_tokens,
      })),
    [timeseries, window],
  );

  const cacheRanked = useMemo(() => {
    const byModel = new Map<
      string,
      { model_id: string; provider_id: string; input: number; cacheRead: number; cost: number }
    >();
    for (const m of filtered) {
      const key = `${m.provider_id}/${m.model_id}`;
      const acc = byModel.get(key) ?? {
        model_id: m.model_id,
        provider_id: m.provider_id,
        input: 0,
        cacheRead: 0,
        cost: 0,
      };
      acc.input += m.input_tokens;
      acc.cacheRead += m.cache_read_tokens;
      acc.cost += m.estimated_cost_usd;
      byModel.set(key, acc);
    }
    return Array.from(byModel.values())
      .map((item) => ({
        ...item,
        ratio:
          item.input + item.cacheRead > 0
            ? item.cacheRead / (item.input + item.cacheRead)
            : 0,
      }))
      .sort((a, b) => b.ratio - a.ratio);
  }, [filtered]);

  const columns = useMemo<ColumnDef<ModelUsageRow, unknown>[]>(
    () => [
      {
        accessorKey: "model_id",
        header: t`Model`,
        cell: ({ row }) => (
          <div>
            <div className="font-medium text-foreground">{row.original.model_id}</div>
            <div className="text-caption text-muted-foreground">
              {row.original.provider_id}
            </div>
          </div>
        ),
      },
      {
        accessorKey: "org_unit",
        header: t`Team`,
        cell: ({ row }) => row.original.org_unit || t`Unassigned`,
      },
      {
        accessorKey: "request_count",
        header: t`Calls`,
        meta: { align: "right" },
        cell: ({ row }) => formatCompactNumber(row.original.request_count),
      },
      {
        accessorKey: "estimated_cost_usd",
        header: t`Est. spend`,
        meta: { align: "right" },
        cell: ({ row }) => formatCurrency(row.original.estimated_cost_usd),
      },
      {
        accessorKey: "cache_hit_ratio",
        header: t`Cache hit`,
        meta: { align: "right" },
        cell: ({ row }) => formatPercent(row.original.cache_hit_ratio),
      },
      {
        accessorKey: "latency_p95_ms",
        header: t`P95 latency`,
        meta: { align: "right" },
        cell: ({ row }) => formatLatencyMs(row.original.latency_p95_ms),
      },
      {
        accessorKey: "error_count",
        header: t`Model errors`,
        meta: { align: "right" },
        cell: ({ row }) => (
          <span
            className={
              row.original.error_count > 0
                ? "font-medium text-status-error tabular-nums"
                : "text-muted-foreground tabular-nums"
            }
          >
            {row.original.error_count}
          </span>
        ),
      },
    ],
    [t],
  );

  return (
    <div className="flex flex-col gap-5">
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <Card className="lg:col-span-8">
          <CardHeader className="pb-2">
            <CardTitle className="text-heading font-semibold text-foreground">
              {t`Token mix over time`}
            </CardTitle>
          </CardHeader>
          <CardContent>
            {tokenSeries.length === 0 ? (
              <EmptyState
                heading={t`No token data yet`}
                description={t`Token breakdown appears as model calls complete.`}
              />
            ) : (
              <div className="h-60 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart
                    data={tokenSeries}
                    margin={{ top: 8, right: 12, left: 0, bottom: 0 }}
                  >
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
                      tickFormatter={(v: number) => formatCompactNumber(v)}
                    />
                    <RechartsTooltip
                      content={
                        <ChartTooltip
                          valueFormatter={(v) => formatCompactNumber(v)}
                        />
                      }
                    />
                    <Area
                      type="monotone"
                      dataKey="cacheRead"
                      stackId="tokens"
                      name={t`Cache read`}
                      stroke="var(--chart-2)"
                      fill="var(--chart-2)"
                      fillOpacity={0.28}
                    />
                    <Area
                      type="monotone"
                      dataKey="input"
                      stackId="tokens"
                      name={t`Input tokens`}
                      stroke="var(--chart-1)"
                      fill="var(--chart-1)"
                      fillOpacity={0.28}
                    />
                    <Area
                      type="monotone"
                      dataKey="output"
                      stackId="tokens"
                      name={t`Output tokens`}
                      stroke="var(--chart-3)"
                      fill="var(--chart-3)"
                      fillOpacity={0.35}
                    />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            )}
          </CardContent>
        </Card>

        <Card className="lg:col-span-4">
          <CardHeader className="pb-2">
            <CardTitle className="text-heading font-semibold text-foreground">
              {t`Cache efficiency by model`}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            {cacheRanked.length === 0 ? (
              <EmptyState
                heading={t`No model rows`}
                description={t`Cache hit ratios appear once model calls are recorded.`}
              />
            ) : (
              cacheRanked.slice(0, 6).map((item) => (
                <div
                  key={`${item.provider_id}-${item.model_id}`}
                  className="space-y-1"
                >
                  <div className="flex items-center justify-between text-caption">
                    <span className="font-medium text-foreground truncate">
                      {item.model_id}
                    </span>
                    <span className="tabular-nums text-muted-foreground">
                      {formatPercent(item.ratio)}
                    </span>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                    <div
                      className="h-full rounded-full bg-chart-2"
                      style={{ width: `${Math.max(3, item.ratio * 100)}%` }}
                    />
                  </div>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <CardTitle className="text-heading font-semibold text-foreground">
              {t`Model usage & latency`}
            </CardTitle>
            <select
              aria-label={t`Filter by provider`}
              value={providerFilter}
              onChange={(e) => setProviderFilter(e.target.value)}
              className="h-8 cursor-pointer rounded-md border border-border bg-card px-2.5 text-caption text-foreground"
            >
              <option value="">{t`All providers`}</option>
              {providers.map((p) => (
                <option key={p} value={p}>
                  {p}
                </option>
              ))}
            </select>
          </div>
        </CardHeader>
        <CardContent>
          <DataGrid
            data={filtered}
            columns={columns}
            isLoading={isLoading}
            emptyHeading={t`No model calls recorded`}
            emptyDescription={t`No model requests match the active filters.`}
            getRowKey={(row, idx) => `${row.provider_id}-${row.model_id}-${row.org_unit}-${idx}`}
            initialSorting={[{ id: "estimated_cost_usd", desc: true }]}
            renderExpandedRow={(row) => (
              <dl className="grid grid-cols-2 gap-3 text-caption sm:grid-cols-5">
                <div>
                  <dt className="text-muted-foreground">{t`Input tokens`}</dt>
                  <dd className="font-semibold tabular-nums text-foreground">
                    {formatCompactNumber(row.input_tokens)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">{t`Output tokens`}</dt>
                  <dd className="font-semibold tabular-nums text-foreground">
                    {formatCompactNumber(row.output_tokens)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">{t`Cache read`}</dt>
                  <dd className="font-semibold tabular-nums text-foreground">
                    {formatCompactNumber(row.cache_read_tokens)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">{t`P50 latency`}</dt>
                  <dd className="font-semibold tabular-nums text-foreground">
                    {formatLatencyMs(row.latency_p50_ms)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">{t`Reasoning tokens`}</dt>
                  <dd className="font-semibold tabular-nums text-foreground">
                    {formatCompactNumber(row.reasoning_tokens)}
                  </dd>
                </div>
              </dl>
            )}
          />
        </CardContent>
      </Card>
    </div>
  );
}
