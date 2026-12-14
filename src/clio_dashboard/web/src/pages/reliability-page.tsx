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
import {
  type GroupedFailureIssue,
  groupFailuresIntoIssues,
} from "@/lib/org-metrics";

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

  const groupedIssues = useMemo(() => {
    const filtered = errorCodeFilter
      ? failures.filter((f) => f.error_code === errorCodeFilter)
      : failures;
    return groupFailuresIntoIssues(filtered);
  }, [failures, errorCodeFilter]);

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

  const columns = useMemo<ColumnDef<GroupedFailureIssue, unknown>[]>(
    () => [
      {
        accessorKey: "error_code",
        header: t`Issue`,
        cell: ({ row }) => {
          const info = describeFailure(row.original);
          const models = row.original.models;
          return (
            <div className="min-w-0">
              <div className="font-medium text-foreground">{info.title}</div>
              {models.length > 0 ? (
                <div className="text-caption text-muted-foreground">
                  {models.join(", ")}
                </div>
              ) : null}
            </div>
          );
        },
      },
      {
        accessorKey: "teams",
        header: t`Affected teams`,
        cell: ({ row }) => {
          const teams = row.original.teams;
          if (teams.length === 0) {
            return <span className="text-muted-foreground">{t`Unassigned`}</span>;
          }
          return (
            <div className="flex flex-wrap gap-1">
              {teams.slice(0, 2).map((team) => (
                <span
                  key={team}
                  className="rounded border border-border bg-muted/50 px-1.5 py-0.5 text-caption text-foreground"
                >
                  {team}
                </span>
              ))}
              {teams.length > 2 ? (
                <span className="rounded bg-muted px-1.5 py-0.5 text-caption font-medium text-muted-foreground">
                  +{teams.length - 2}
                </span>
              ) : null}
            </div>
          );
        },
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
        accessorKey: "latency_p95_ms",
        header: t`P95 latency`,
        meta: { align: "right" },
        cell: ({ row }) => formatLatencyMs(row.original.latency_p95_ms),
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
          <div className="flex flex-wrap items-center justify-between gap-3">
            <CardTitle className="text-heading font-semibold text-foreground">
              {t`Turn latency & tool errors`}
            </CardTitle>
            <div className="flex flex-wrap items-center gap-4 text-caption text-muted-foreground">
              <span className="inline-flex items-center gap-1.5">
                <span
                  className="h-0.5 w-4 rounded-full bg-chart-1"
                  aria-hidden="true"
                />
                <span>{t`P95 latency (s)`}</span>
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span
                  className="h-0.5 w-4 rounded-full bg-chart-2"
                  aria-hidden="true"
                />
                <span>{t`P50 latency (s)`}</span>
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span
                  className="size-2.5 rounded-[2px] bg-destructive/55"
                  aria-hidden="true"
                />
                <span>{t`Tool errors (count)`}</span>
              </span>
            </div>
          </div>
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
                  margin={{ top: 8, right: 16, left: 8, bottom: 0 }}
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
                    width={58}
                    tickFormatter={(v: number) => `${v} s`}
                    label={{
                      value: t`Latency (s)`,
                      angle: -90,
                      position: "insideLeft",
                      style: { fontSize: 11, fill: "var(--muted-foreground)" },
                    }}
                  />
                  <YAxis
                    yAxisId="err"
                    orientation="right"
                    allowDecimals={false}
                    tick={{ fontSize: 11, fill: "var(--muted-foreground)" }}
                    tickLine={false}
                    axisLine={false}
                    width={54}
                    label={{
                      value: t`Tool errors`,
                      angle: 90,
                      position: "insideRight",
                      style: { fontSize: 11, fill: "var(--muted-foreground)" },
                    }}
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
                    fill="var(--destructive)"
                    fillOpacity={0.55}
                    radius={[3, 3, 0, 0]}
                    maxBarSize={24}
                    isAnimationActive={false}
                  />
                  <Line
                    yAxisId="lat"
                    type="linear"
                    dataKey="p95Sec"
                    name={t`P95 latency`}
                    stroke="var(--chart-1)"
                    strokeWidth={2}
                    dot={false}
                    isAnimationActive={false}
                  />
                  <Line
                    yAxisId="lat"
                    type="linear"
                    dataKey="p50Sec"
                    name={t`P50 latency`}
                    stroke="var(--chart-2)"
                    strokeWidth={1.75}
                    dot={false}
                    isAnimationActive={false}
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
            data={groupedIssues}
            columns={columns}
            isLoading={isLoading}
            emptyHeading={t`No failure hotspots recorded`}
            emptyDescription={t`No errors match the current filters in this time window.`}
            getRowKey={(row) => row.key}
            initialSorting={[{ id: "occurrences", desc: true }]}
            renderExpandedRow={(row) => (
              <div className="space-y-3">
                <div className="text-caption font-medium text-muted-foreground">
                  {t`Sample trace metadata (content & PII stripped at ingest)`}
                </div>
                <dl className="grid grid-cols-2 gap-3 text-caption sm:grid-cols-5">
                  <div>
                    <dt className="text-muted-foreground">{t`Error code`}</dt>
                    <dd className="font-mono text-foreground">
                      {row.error_code}
                      {row.operation_names.length > 0
                        ? ` / ${row.operation_names.join(", ")}`
                        : ""}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">{t`Models`}</dt>
                    <dd className="font-mono text-foreground">
                      {row.models.length > 0 ? row.models.join(", ") : "—"}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">{t`Capability`}</dt>
                    <dd className="font-mono text-foreground">{row.capability_name || "—"}</dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">{t`First seen`}</dt>
                    <dd className="text-foreground">{formatRelativeTime(row.first_seen_at)}</dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">{t`Affected teams`}</dt>
                    <dd className="text-foreground">
                      {row.teams.length > 0 ? row.teams.join(", ") : t`Unassigned`}
                    </dd>
                  </div>
                </dl>
                {row.sample_traces.length > 0 ? (
                  <div className="divide-y divide-border/60 rounded-md border border-border/70">
                    {row.sample_traces.map((tr, idx) => (
                      <div
                        key={`${tr.org_unit}-${tr.sample_session_id ?? idx}`}
                        className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 text-caption"
                      >
                        <span className="font-medium text-foreground">{tr.org_unit}</span>
                        <span className="text-muted-foreground">
                          {tr.model_id ? `${tr.provider_id} / ${tr.model_id}` : "—"}
                        </span>
                        <span className="font-mono text-muted-foreground truncate">
                          {tr.sample_session_id || "—"}
                        </span>
                        <span className="tabular-nums font-medium text-status-error">
                          {tr.occurrences}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : null}
              </div>
            )}
          />
        </CardContent>
      </Card>
    </div>
  );
}
