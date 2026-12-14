import { useMemo } from "react";
import { useLingui } from "@lingui/react/macro";
import type { ColumnDef } from "@tanstack/react-table";
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip as RechartsTooltip,
  XAxis,
  YAxis,
} from "recharts";
import type {
  FailureHotspotRow,
  TelemetryTimeseriesPoint,
  TimeWindowPreset,
} from "@/api/contracts";
import { useFailurePresentation } from "@/components/dashboard/failure-labels";
import { ChartTooltip } from "@/components/reui/chart-tooltip";
import { DataGrid } from "@/components/reui/data-grid";
import { EmptyState } from "@/components/shared/empty-state";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  formatBucketLabel,
  formatLatencyMs,
  formatRelativeTime,
} from "@/lib/format";

interface ReliabilityPageProps {
  failures: FailureHotspotRow[];
  timeseries: TelemetryTimeseriesPoint[];
  window: TimeWindowPreset;
  errorCodeFilter: string;
  onErrorCodeChange: (code: string) => void;
  isLoading: boolean;
}

export function ReliabilityPage({
  failures,
  timeseries,
  window,
  errorCodeFilter,
  onErrorCodeChange,
  isLoading,
}: ReliabilityPageProps) {
  const { t } = useLingui();
  const describeFailure = useFailurePresentation();

  const errorCodes = useMemo(
    () => [...new Set(failures.map((f) => f.error_code).filter(Boolean))].sort(),
    [failures],
  );

  const filtered = useMemo(
    () =>
      errorCodeFilter
        ? failures.filter((f) => f.error_code === errorCodeFilter)
        : failures,
    [failures, errorCodeFilter],
  );

  const chartData = useMemo(
    () =>
      timeseries.map((pt) => ({
        label: formatBucketLabel(pt.bucket_start, window),
        p50Sec: Number((pt.turn_latency_p50_ms / 1000).toFixed(2)),
        p95Sec: Number((pt.turn_latency_p95_ms / 1000).toFixed(2)),
        toolErrors: pt.error_count,
      })),
    [timeseries, window],
  );

  const columns = useMemo<ColumnDef<FailureHotspotRow, unknown>[]>(
    () => [
      {
        accessorKey: "error_code",
        header: t`Issue`,
        cell: ({ row }) => {
          const info = describeFailure(row.original);
          return (
            <div className="min-w-0">
              <div className="font-medium text-foreground">{info.title}</div>
              <div className="font-mono text-caption text-muted-foreground">
                {info.code}
              </div>
            </div>
          );
        },
      },
      {
        accessorKey: "org_unit",
        header: t`Team`,
        cell: ({ row }) => row.original.org_unit || t`Unassigned`,
      },
      {
        accessorKey: "occurrences",
        header: t`Events`,
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="font-semibold tabular-nums text-status-error">
            {row.original.occurrences}
          </span>
        ),
      },
      {
        accessorKey: "affected_seats",
        header: t`Affected seats`,
        meta: { align: "right" },
      },
      {
        accessorKey: "latency_p99_ms",
        header: t`P99 latency`,
        meta: { align: "right" },
        cell: ({ row }) => formatLatencyMs(row.original.latency_p99_ms),
      },
      {
        accessorKey: "last_seen_at",
        header: t`Last seen`,
        meta: { align: "right" },
        cell: ({ row }) => formatRelativeTime(row.original.last_seen_at),
      },
    ],
    [t, describeFailure],
  );

  return (
    <div className="flex flex-col gap-5">
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-heading font-semibold text-foreground">
            {t`Turn latency & tool errors`}
          </CardTitle>
        </CardHeader>
        <CardContent>
          {chartData.length === 0 ? (
            <EmptyState
              heading={t`No latency data yet`}
              description={t`Latency percentiles and tool error counts appear as turns complete.`}
            />
          ) : (
            <div className="h-64 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart
                  data={chartData}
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
                    yAxisId="lat"
                    tick={{ fontSize: 11, fill: "var(--muted-foreground)" }}
                    tickLine={false}
                    axisLine={false}
                    width={46}
                    tickFormatter={(v: number) => `${v} s`}
                  />
                  <YAxis
                    yAxisId="err"
                    orientation="right"
                    allowDecimals={false}
                    tick={{ fontSize: 11, fill: "var(--muted-foreground)" }}
                    tickLine={false}
                    axisLine={false}
                    width={36}
                  />
                  <RechartsTooltip
                    content={
                      <ChartTooltip
                        valueFormatter={(val, name) =>
                          name.includes("error") || name.includes("Error")
                            ? `${Math.round(val)}`
                            : `${val.toFixed(2)} s`
                        }
                      />
                    }
                  />
                  <Bar
                    yAxisId="err"
                    dataKey="toolErrors"
                    name={t`Tool errors`}
                    fill="var(--status-error)"
                    fillOpacity={0.35}
                    radius={[3, 3, 0, 0]}
                    maxBarSize={24}
                  />
                  <Line
                    yAxisId="lat"
                    type="monotone"
                    dataKey="p95Sec"
                    name={t`P95 latency`}
                    stroke="var(--chart-1)"
                    strokeWidth={2}
                    dot={false}
                  />
                  <Line
                    yAxisId="lat"
                    type="monotone"
                    dataKey="p50Sec"
                    name={t`P50 latency`}
                    stroke="var(--chart-2)"
                    strokeWidth={1.75}
                    dot={false}
                  />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <CardTitle className="text-heading font-semibold text-foreground">
              {t`Failure issues`}
            </CardTitle>
            <select
              aria-label={t`Filter by error code`}
              value={errorCodeFilter}
              onChange={(e) => onErrorCodeChange(e.target.value)}
              className="h-8 cursor-pointer rounded-md border border-border bg-card px-2.5 text-caption text-foreground"
            >
              <option value="">{t`All error codes`}</option>
              {errorCodes.map((code) => (
                <option key={code} value={code}>
                  {code}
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
            emptyHeading={t`No failure hotspots recorded`}
            emptyDescription={t`No errors match the current filters in this time window.`}
            getRowKey={(row, idx) =>
              `${row.error_code}-${row.operation_name}-${row.org_unit}-${idx}`
            }
            initialSorting={[{ id: "occurrences", desc: true }]}
            renderExpandedRow={(row) => (
              <div className="space-y-2">
                <div className="text-caption font-medium text-muted-foreground">
                  {t`Sample trace metadata (content & PII stripped at ingest)`}
                </div>
                <dl className="grid grid-cols-2 gap-3 text-caption sm:grid-cols-5">
                  <div>
                    <dt className="text-muted-foreground">{t`Operation`}</dt>
                    <dd className="font-mono text-foreground">{row.operation_name || "—"}</dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">{t`Capability`}</dt>
                    <dd className="font-mono text-foreground">{row.capability_name || "—"}</dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">{t`Provider / model`}</dt>
                    <dd className="text-foreground">
                      {row.model_id ? `${row.provider_id} / ${row.model_id}` : "—"}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">{t`First seen`}</dt>
                    <dd className="text-foreground">{formatRelativeTime(row.first_seen_at)}</dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">{t`Sample session ID`}</dt>
                    <dd className="font-mono text-foreground truncate">
                      {row.sample_session_id || "—"}
                    </dd>
                  </div>
                </dl>
              </div>
            )}
          />
        </CardContent>
      </Card>
    </div>
  );
}
