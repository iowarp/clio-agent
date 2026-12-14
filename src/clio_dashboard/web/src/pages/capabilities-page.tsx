import { useMemo, useState } from "react";
import { useLingui } from "@lingui/react/macro";
import type { ColumnDef } from "@tanstack/react-table";
import type { CapabilityKind, CapabilityUsageRow } from "@/api/contracts";
import { DataGrid } from "@/components/reui/data-grid";
import { EmptyState } from "@/components/shared/empty-state";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  formatCompactNumber,
  formatLatencyMs,
  formatPercent,
} from "@/lib/format";
import { groupCapabilitiesByName } from "@/lib/org-metrics";

interface CapabilitiesPageProps {
  capabilities: CapabilityUsageRow[];
  isLoading: boolean;
}

export function CapabilitiesPage({
  capabilities,
  isLoading,
}: CapabilitiesPageProps) {
  const { t } = useLingui();
  const [kindFilter, setKindFilter] = useState<CapabilityKind | "">("");

  const filtered = useMemo(
    () =>
      kindFilter
        ? capabilities.filter((c) => c.capability_kind === kindFilter)
        : capabilities,
    [capabilities, kindFilter],
  );

  const grouped = useMemo(() => groupCapabilitiesByName(filtered), [filtered]);
  const maxInvocations = Math.max(...grouped.map((g) => g.invocations), 1);

  const columns = useMemo<ColumnDef<CapabilityUsageRow, unknown>[]>(
    () => [
      {
        accessorKey: "capability_name",
        header: t`Capability`,
        cell: ({ row }) => (
          <div>
            <div className="font-medium text-foreground">
              {row.original.capability_name}
            </div>
            <div className="text-caption text-muted-foreground">
              {row.original.capability_kind} ({row.original.tool_family})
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
        accessorKey: "invocations",
        header: t`Invocations`,
        meta: { align: "right" },
        cell: ({ row }) => formatCompactNumber(row.original.invocations),
      },
      {
        accessorKey: "failure_count",
        header: t`Tool errors`,
        meta: { align: "right" },
        cell: ({ row }) => (
          <span
            className={
              row.original.failure_count > 0
                ? "font-medium text-status-error tabular-nums"
                : "text-muted-foreground tabular-nums"
            }
          >
            {row.original.failure_count}
          </span>
        ),
      },
      {
        accessorKey: "success_rate",
        header: t`Success`,
        meta: { align: "right" },
        cell: ({ row }) => formatPercent(row.original.success_rate),
      },
      {
        accessorKey: "duration_p95_ms",
        header: t`P95 duration`,
        meta: { align: "right" },
        cell: ({ row }) => formatLatencyMs(row.original.duration_p95_ms),
      },
      {
        accessorKey: "active_seats",
        header: t`Seats`,
        meta: { align: "right" },
      },
    ],
    [t],
  );

  return (
    <div className="flex flex-col gap-5">
      <Card>
        <CardHeader className="pb-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="text-heading font-semibold text-foreground">
              {t`Top tools, skills & compute adapters`}
            </CardTitle>
            <select
              aria-label={t`Capability kind`}
              value={kindFilter}
              onChange={(e) => setKindFilter(e.target.value as CapabilityKind | "")}
              className="h-8 cursor-pointer rounded-md border border-border bg-card px-2.5 text-caption text-foreground"
            >
              <option value="">{t`All kinds`}</option>
              <option value="tool">{t`Tools`}</option>
              <option value="compute_adapter">{t`Compute & clusters`}</option>
              <option value="skill">{t`Skills`}</option>
              <option value="viewer">{t`Viewers`}</option>
            </select>
          </div>
        </CardHeader>
        <CardContent>
          {grouped.length === 0 ? (
            <EmptyState
              heading={t`No capability invocations recorded`}
              description={t`Tool, skill, and compute adapter counts appear here once turns execute.`}
            />
          ) : (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {grouped.slice(0, 8).map((item) => (
                <div
                  key={`${item.capability_kind}-${item.capability_name}`}
                  className="rounded-lg border border-border bg-muted/20 p-3 space-y-2"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="font-medium text-ui text-foreground truncate">
                        {item.capability_name}
                      </div>
                      <div className="text-caption text-muted-foreground">
                        {item.tool_family}
                      </div>
                    </div>
                    <span className="text-meta font-semibold tabular-nums text-foreground">
                      {formatCompactNumber(item.invocations)}
                    </span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
                    <div
                      className="h-full rounded-full bg-chart-3"
                      style={{
                        width: `${Math.max(4, (item.invocations / maxInvocations) * 100)}%`,
                      }}
                    />
                  </div>
                  <div className="flex items-center justify-between text-caption text-muted-foreground">
                    <span>{formatPercent(item.success_rate)}</span>
                    <span>{formatLatencyMs(item.duration_p95_ms)}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-heading font-semibold text-foreground">
            {t`Capability usage by team`}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <DataGrid
            data={filtered}
            columns={columns}
            isLoading={isLoading}
            emptyHeading={t`No capability rows`}
            emptyDescription={t`Try changing the capability kind filter or widening the time window.`}
            getRowKey={(row, idx) =>
              `${row.capability_kind}-${row.capability_name}-${row.org_unit}-${idx}`
            }
            initialSorting={[{ id: "invocations", desc: true }]}
          />
        </CardContent>
      </Card>
    </div>
  );
}
