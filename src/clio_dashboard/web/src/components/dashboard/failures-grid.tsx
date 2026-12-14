import { useMemo } from "react";
import { Trans, useLingui } from "@lingui/react/macro";
import type { ColumnDef } from "@tanstack/react-table";
import type { FailureHotspotRow, TelemetryScope } from "@/api/contracts";
import {
  formatDurationMs,
  formatInt,
  formatTimestamp,
} from "@/api/format";
import { DataGrid } from "@/components/reui/data-grid";
import {
  Frame,
  FrameHeader,
  FramePanel,
  FrameTitle,
} from "@/components/reui/frame";
import { StatusIndicator } from "@/components/shared/status-indicator";

interface FailuresGridProps {
  scope: TelemetryScope;
  rows: FailureHotspotRow[];
  isLoading: boolean;
  locale: string;
  selectedKey: string | null;
  onSelectFailure: (row: FailureHotspotRow) => void;
}

export function failureRowKey(row: FailureHotspotRow): string {
  return `fail:${row.error_code}:${row.operation_name}:${row.model_id}:${row.capability_name}:${row.org_unit}`;
}

export function FailuresGrid({
  scope,
  rows,
  isLoading,
  locale,
  selectedKey,
  onSelectFailure,
}: FailuresGridProps) {
  const { t } = useLingui();

  const columns = useMemo<ColumnDef<FailureHotspotRow, unknown>[]>(() => {
    const cols: ColumnDef<FailureHotspotRow, unknown>[] = [
      {
        accessorKey: "error_code",
        header: t`Error code`,
        cell: ({ row }) => (
          <StatusIndicator
            tone={row.original.occurrences >= 5 ? "error" : "degraded"}
            label={row.original.error_code}
            className="font-mono"
          />
        ),
      },
      {
        accessorKey: "operation_name",
        header: t`Operation`,
        cell: ({ row }) => (
          <span className="text-meta text-foreground">
            {row.original.operation_name || "—"}
          </span>
        ),
      },
      {
        id: "target",
        accessorFn: (r) => r.capability_name || r.model_id || r.provider_id,
        header: t`Model or capability`,
        cell: ({ row }) => (
          <span className="font-mono text-caption text-muted-foreground">
            {row.original.capability_name ||
              row.original.model_id ||
              row.original.provider_id ||
              "—"}
          </span>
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
        accessorKey: "occurrences",
        header: t`Occurrences`,
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="font-medium text-destructive-text">
            {formatInt(row.original.occurrences, locale)}
          </span>
        ),
      },
      ...(scope === "organization"
        ? ([
            {
              accessorKey: "affected_seats",
              header: t`Affected seats`,
              meta: { align: "right" },
              cell: ({ row }) => formatInt(row.original.affected_seats, locale),
            },
          ] as ColumnDef<FailureHotspotRow, unknown>[])
        : []),
      {
        accessorKey: "latency_p99_ms",
        header: t`P99 latency`,
        meta: { align: "right" },
        cell: ({ row }) => formatDurationMs(row.original.latency_p99_ms, locale),
      },
      {
        accessorKey: "last_seen_at",
        header: t`Last seen`,
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="text-caption text-muted-foreground">
            {formatTimestamp(row.original.last_seen_at, locale)}
          </span>
        ),
      },
    );

    return cols;
  }, [scope, locale, t]);

  return (
    <Frame spacing="sm">
      <FrameHeader>
        <FrameTitle className="text-h3 font-heading font-medium text-foreground">
          <Trans>Grouped failure signatures and tail-latency outliers</Trans>
        </FrameTitle>
      </FrameHeader>
      <FramePanel>
        <DataGrid
          data={rows}
          columns={columns}
          isLoading={isLoading}
          emptyHeading={t`No operational failures in this window`}
          emptyDescription={t`Typed error codes, rate limits, timeouts, and sandbox or storage alerts will be grouped here when they occur.`}
          onRowClick={onSelectFailure}
          selectedRowKey={selectedKey}
          getRowKey={(r) => failureRowKey(r)}
          initialSorting={[{ id: "occurrences", desc: true }]}
        />
      </FramePanel>
    </Frame>
  );
}
