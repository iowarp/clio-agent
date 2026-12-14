import { useMemo } from "react";
import { Trans, useLingui } from "@lingui/react/macro";
import type { ColumnDef } from "@tanstack/react-table";
import type {
  CohortUsageRow,
  ModelUsageRow,
  TelemetryScope,
} from "@/api/contracts";
import {
  formatCompact,
  formatDurationMs,
  formatInt,
  formatPercent,
  formatUsd,
} from "@/api/format";
import { DataGrid } from "@/components/reui/data-grid";
import {
  Frame,
  FrameHeader,
  FramePanel,
  FrameTitle,
} from "@/components/reui/frame";
import { StatusIndicator } from "@/components/shared/status-indicator";

interface ModelsGridProps {
  scope: TelemetryScope;
  rows: ModelUsageRow[];
  cohorts: CohortUsageRow[];
  isLoading: boolean;
  locale: string;
  selectedKey: string | null;
  onSelectModel: (row: ModelUsageRow) => void;
  onSelectCohort: (row: CohortUsageRow) => void;
}

export function modelRowKey(row: ModelUsageRow): string {
  return `model:${row.provider_id}:${row.model_id}:${row.org_unit}`;
}

export function cohortRowKey(row: CohortUsageRow): string {
  return `cohort:${row.org_unit}`;
}

export function ModelsGrid({
  scope,
  rows,
  cohorts,
  isLoading,
  locale,
  selectedKey,
  onSelectModel,
  onSelectCohort,
}: ModelsGridProps) {
  const { t } = useLingui();

  const modelColumns = useMemo<ColumnDef<ModelUsageRow, unknown>[]>(() => {
    const cols: ColumnDef<ModelUsageRow, unknown>[] = [
      {
        accessorKey: "model_id",
        header: t`Model`,
        cell: ({ row }) => (
          <div className="flex flex-col min-w-0 max-w-[240px]">
            <span className="font-mono text-meta font-medium text-foreground truncate">
              {row.original.model_id}
            </span>
            <span className="text-caption text-muted-foreground truncate">
              {row.original.provider_id}
            </span>
          </div>
        ),
      },
    ];

    if (scope === "organization") {
      cols.push({
        accessorKey: "org_unit",
        header: t`Cohort`,
        cell: ({ row }) => (
          <span className="text-meta text-foreground">
            {row.original.org_unit || "—"}
          </span>
        ),
      });
    }

    cols.push(
      {
        accessorKey: "request_count",
        header: t`Requests`,
        meta: { align: "right" },
        cell: ({ row }) => formatInt(row.original.request_count, locale),
      },
      {
        accessorKey: "estimated_cost_usd",
        header: t`Est. spend`,
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="font-medium text-foreground">
            {formatUsd(row.original.estimated_cost_usd, locale)}
          </span>
        ),
      },
      {
        id: "tokens_total",
        accessorFn: (r) =>
          r.input_tokens +
          r.output_tokens +
          r.cache_read_tokens +
          r.cache_creation_tokens +
          r.reasoning_tokens,
        header: t`Tokens`,
        meta: { align: "right" },
        cell: ({ getValue }) => formatCompact(Number(getValue()), locale),
      },
      {
        accessorKey: "cache_hit_ratio",
        header: t`Cache hit`,
        meta: { align: "right" },
        cell: ({ row }) => formatPercent(row.original.cache_hit_ratio, locale),
      },
      {
        accessorKey: "latency_p50_ms",
        header: t`P50 latency`,
        meta: { align: "right" },
        cell: ({ row }) => formatDurationMs(row.original.latency_p50_ms, locale),
      },
      {
        accessorKey: "latency_p95_ms",
        header: t`P95 latency`,
        meta: { align: "right" },
        cell: ({ row }) => formatDurationMs(row.original.latency_p95_ms, locale),
      },
      {
        accessorKey: "error_count",
        header: t`Errors`,
        meta: { align: "right" },
        cell: ({ row }) =>
          row.original.error_count > 0 ? (
            <span className="text-destructive-text font-medium">
              {formatInt(row.original.error_count, locale)}
            </span>
          ) : (
            <span className="text-muted-foreground">0</span>
          ),
      },
    );

    return cols;
  }, [scope, locale, t]);

  const cohortColumns = useMemo<ColumnDef<CohortUsageRow, unknown>[]>(
    () => [
      {
        accessorKey: "org_unit",
        header: t`Cohort`,
        cell: ({ row }) => (
          <span className="font-medium text-foreground">
            {row.original.org_unit || t`Unassigned`}
          </span>
        ),
      },
      {
        accessorKey: "active_seats",
        header: t`Active seats`,
        meta: { align: "right" },
        cell: ({ row }) => formatInt(row.original.active_seats, locale),
      },
      {
        accessorKey: "turns",
        header: t`Turns`,
        meta: { align: "right" },
        cell: ({ row }) => formatInt(row.original.turns, locale),
      },
      {
        accessorKey: "estimated_cost_usd",
        header: t`Est. spend`,
        meta: { align: "right" },
        cell: ({ row }) => formatUsd(row.original.estimated_cost_usd, locale),
      },
      {
        accessorKey: "total_tokens",
        header: t`Tokens`,
        meta: { align: "right" },
        cell: ({ row }) => formatCompact(row.original.total_tokens, locale),
      },
      {
        accessorKey: "cache_hit_ratio",
        header: t`Cache hit`,
        meta: { align: "right" },
        cell: ({ row }) =>
          row.original.cache_hit_ratio !== null
            ? formatPercent(row.original.cache_hit_ratio, locale)
            : "—",
      },
      {
        accessorKey: "success_rate",
        header: t`Success rate`,
        cell: ({ row }) => (
          <StatusIndicator
            tone={
              row.original.success_rate >= 0.95
                ? "healthy"
                : row.original.success_rate >= 0.85
                  ? "degraded"
                  : "error"
            }
            label={formatPercent(row.original.success_rate, locale)}
          />
        ),
      },
      {
        accessorKey: "turn_latency_p95_ms",
        header: t`P95 latency`,
        meta: { align: "right" },
        cell: ({ row }) =>
          row.original.turn_latency_p95_ms !== null
            ? formatDurationMs(row.original.turn_latency_p95_ms, locale)
            : "—",
      },
    ],
    [locale, t],
  );

  const totalModelSpend = useMemo(
    () => rows.reduce((sum, r) => sum + r.estimated_cost_usd, 0),
    [rows],
  );
  const totalCohortSpend = useMemo(
    () => cohorts.reduce((sum, c) => sum + c.estimated_cost_usd, 0),
    [cohorts],
  );
  const topModels = useMemo(
    () =>
      [...rows]
        .sort((a, b) => b.estimated_cost_usd - a.estimated_cost_usd)
        .slice(0, 5),
    [rows],
  );
  const topCohorts = useMemo(
    () =>
      [...cohorts]
        .sort((a, b) => b.estimated_cost_usd - a.estimated_cost_usd)
        .slice(0, 5),
    [cohorts],
  );

  const barColors = [
    "var(--chart-1)",
    "var(--chart-4)",
    "var(--chart-2)",
    "var(--chart-5)",
    "var(--chart-3)",
  ];

  return (
    <div className="flex flex-col gap-4">
      {!isLoading && topModels.length > 0 ? (
        <div
          className={
            scope === "organization" && topCohorts.length > 0
              ? "grid grid-cols-1 gap-4 lg:grid-cols-2"
              : "grid grid-cols-1 gap-4"
          }
        >
          <Frame spacing="sm">
            <FrameHeader>
              <FrameTitle className="text-h3 font-heading font-medium text-foreground">
                <Trans>Spend share by model</Trans>
              </FrameTitle>
            </FrameHeader>
            <FramePanel className="flex flex-col gap-3">
              {topModels.map((row, idx) => {
                const share =
                  totalModelSpend > 0
                    ? row.estimated_cost_usd / totalModelSpend
                    : 0;
                const tokens =
                  row.input_tokens +
                  row.output_tokens +
                  row.cache_read_tokens +
                  row.cache_creation_tokens +
                  row.reasoning_tokens;
                const color = barColors[idx % barColors.length];
                return (
                  <button
                    key={modelRowKey(row)}
                    type="button"
                    onClick={() => onSelectModel(row)}
                    className="group flex w-full cursor-pointer flex-col gap-1.5 rounded-md p-1.5 text-left transition-colors hover:bg-hover"
                  >
                    <div className="flex items-baseline justify-between gap-2 min-w-0">
                      <div className="flex items-baseline gap-2 min-w-0">
                        <span className="font-mono text-meta font-medium text-foreground truncate">
                          {row.model_id}
                        </span>
                        {scope === "organization" && row.org_unit ? (
                          <span className="text-caption text-muted-foreground truncate">
                            {row.org_unit}
                          </span>
                        ) : null}
                      </div>
                      <div className="flex items-baseline gap-2 shrink-0 tabular-nums">
                        <span className="text-meta font-semibold text-foreground">
                          {formatUsd(row.estimated_cost_usd, locale)}
                        </span>
                        <span className="text-caption text-muted-foreground">
                          {formatPercent(share, locale)}
                        </span>
                      </div>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-secondary">
                      <div
                        className="h-full rounded-full transition-all"
                        style={{
                          width: `${Math.max(4, Math.round(share * 100))}%`,
                          backgroundColor: color,
                        }}
                      />
                    </div>
                    <div className="flex flex-wrap items-center justify-between gap-2 text-caption text-muted-foreground tabular-nums">
                      <span>
                        {t`${formatInt(row.request_count, locale)} requests`}
                      </span>
                      <span>
                        {t`${formatCompact(tokens, locale)} tokens`}
                      </span>
                      <span>
                        {t`Cache ${formatPercent(row.cache_hit_ratio, locale)}`}
                      </span>
                    </div>
                  </button>
                );
              })}
            </FramePanel>
          </Frame>

          {scope === "organization" && topCohorts.length > 0 ? (
            <Frame spacing="sm">
              <FrameHeader>
                <FrameTitle className="text-h3 font-heading font-medium text-foreground">
                  <Trans>Budget share by cohort</Trans>
                </FrameTitle>
              </FrameHeader>
              <FramePanel className="flex flex-col gap-3">
                {topCohorts.map((row, idx) => {
                  const share =
                    totalCohortSpend > 0
                      ? row.estimated_cost_usd / totalCohortSpend
                      : 0;
                  const color = barColors[idx % barColors.length];
                  return (
                    <button
                      key={cohortRowKey(row)}
                      type="button"
                      onClick={() => onSelectCohort(row)}
                      className="group flex w-full cursor-pointer flex-col gap-1.5 rounded-md p-1.5 text-left transition-colors hover:bg-hover"
                    >
                      <div className="flex items-baseline justify-between gap-2 min-w-0">
                        <span className="text-meta font-medium text-foreground truncate">
                          {row.org_unit || t`Unassigned`}
                        </span>
                        <div className="flex items-baseline gap-2 shrink-0 tabular-nums">
                          <span className="text-meta font-semibold text-foreground">
                            {formatUsd(row.estimated_cost_usd, locale)}
                          </span>
                          <span className="text-caption text-muted-foreground">
                            {formatPercent(share, locale)}
                          </span>
                        </div>
                      </div>
                      <div className="h-2 w-full overflow-hidden rounded-full bg-secondary">
                        <div
                          className="h-full rounded-full transition-all"
                          style={{
                            width: `${Math.max(4, Math.round(share * 100))}%`,
                            backgroundColor: color,
                          }}
                        />
                      </div>
                      <div className="flex flex-wrap items-center justify-between gap-2 text-caption text-muted-foreground tabular-nums">
                        <span>
                          {t`${formatInt(row.active_seats, locale)} seats`}
                        </span>
                        <span>
                          {t`${formatInt(row.turns, locale)} turns`}
                        </span>
                        <span>
                          {t`${formatCompact(row.total_tokens, locale)} tokens`}
                        </span>
                      </div>
                    </button>
                  );
                })}
              </FramePanel>
            </Frame>
          ) : null}
        </div>
      ) : null}

      <Frame spacing="sm">
        <FrameHeader>
          <FrameTitle className="text-h3 font-heading font-medium text-foreground">
            <Trans>Spend, cache efficiency, and latency by model</Trans>
          </FrameTitle>
        </FrameHeader>
        <FramePanel>
          <DataGrid
            data={rows}
            columns={modelColumns}
            isLoading={isLoading}
            emptyHeading={t`No model requests recorded`}
            emptyDescription={t`Model token counts, spend estimates, and latency percentiles will appear after agent turns run.`}
            onRowClick={onSelectModel}
            selectedRowKey={selectedKey}
            getRowKey={(r) => modelRowKey(r)}
            initialSorting={[{ id: "estimated_cost_usd", desc: true }]}
          />
        </FramePanel>
      </Frame>

      {scope === "organization" && cohorts.length > 0 ? (
        <Frame spacing="sm">
          <FrameHeader>
            <FrameTitle className="text-h3 font-heading font-medium text-foreground">
              <Trans>Usage and spend by cohort</Trans>
            </FrameTitle>
          </FrameHeader>
          <FramePanel>
            <DataGrid
              data={cohorts}
              columns={cohortColumns}
              isLoading={isLoading}
              emptyHeading={t`No cohort rollups yet`}
              emptyDescription={t`Enrolled seats reporting an org unit or cohort label will roll up here.`}
              onRowClick={onSelectCohort}
              selectedRowKey={selectedKey}
              getRowKey={(r) => cohortRowKey(r)}
              initialSorting={[{ id: "estimated_cost_usd", desc: true }]}
            />
          </FramePanel>
        </Frame>
      ) : null}
    </div>
  );
}
