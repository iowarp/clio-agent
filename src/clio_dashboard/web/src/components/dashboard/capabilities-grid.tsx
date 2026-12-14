import { useMemo } from "react";
import { Trans, useLingui } from "@lingui/react/macro";
import type { ColumnDef } from "@tanstack/react-table";
import type {
  CapabilityKind,
  CapabilityUsageRow,
  TelemetryScope,
} from "@/api/contracts";
import {
  formatDurationMs,
  formatInt,
  formatPercent,
} from "@/api/format";
import { DataGrid } from "@/components/reui/data-grid";
import {
  Frame,
  FrameHeader,
  FramePanel,
  FrameTitle,
} from "@/components/reui/frame";
import { StatusIndicator } from "@/components/shared/status-indicator";

interface CapabilitiesGridProps {
  scope: TelemetryScope;
  rows: CapabilityUsageRow[];
  isLoading: boolean;
  locale: string;
  selectedKey: string | null;
  onSelectCapability: (row: CapabilityUsageRow) => void;
}

export function capabilityRowKey(row: CapabilityUsageRow): string {
  return `cap:${row.capability_kind}:${row.capability_name}:${row.org_unit}`;
}

export function CapabilitiesGrid({
  scope,
  rows,
  isLoading,
  locale,
  selectedKey,
  onSelectCapability,
}: CapabilitiesGridProps) {
  const { t } = useLingui();

  const columns = useMemo<ColumnDef<CapabilityUsageRow, unknown>[]>(() => {
    const kindLabel = (kind: CapabilityKind): string => {
      switch (kind) {
        case "tool":
          return t`Tool`;
        case "skill":
          return t`Skill`;
        case "viewer":
          return t`Viewer`;
        case "compute_adapter":
          return t`Compute adapter`;
      }
    };

    const cols: ColumnDef<CapabilityUsageRow, unknown>[] = [
      {
        accessorKey: "capability_name",
        header: t`Capability`,
        cell: ({ row }) => (
          <div className="flex flex-col min-w-0 max-w-[260px]">
            <span className="font-mono text-meta font-medium text-foreground truncate">
              {row.original.capability_name}
            </span>
            {row.original.tool_family ? (
              <span className="text-caption text-muted-foreground truncate">
                {row.original.tool_family}
              </span>
            ) : null}
          </div>
        ),
      },
      {
        accessorKey: "capability_kind",
        header: t`Category`,
        cell: ({ row }) => (
          <span className="text-meta text-muted-foreground">
            {kindLabel(row.original.capability_kind)}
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
        accessorKey: "invocations",
        header: t`Invocations`,
        meta: { align: "right" },
        cell: ({ row }) => formatInt(row.original.invocations, locale),
      },
      {
        accessorKey: "success_rate",
        header: t`Success rate`,
        cell: ({ row }) => (
          <StatusIndicator
            tone={
              row.original.success_rate >= 0.95
                ? "healthy"
                : row.original.success_rate >= 0.8
                  ? "degraded"
                  : "error"
            }
            label={formatPercent(row.original.success_rate, locale)}
          />
        ),
      },
      {
        accessorKey: "failure_count",
        header: t`Failures`,
        meta: { align: "right" },
        cell: ({ row }) =>
          row.original.failure_count > 0 ? (
            <span className="text-destructive-text font-medium">
              {formatInt(row.original.failure_count, locale)}
            </span>
          ) : (
            <span className="text-muted-foreground">0</span>
          ),
      },
      {
        accessorKey: "duration_p50_ms",
        header: t`P50 duration`,
        meta: { align: "right" },
        cell: ({ row }) => formatDurationMs(row.original.duration_p50_ms, locale),
      },
      {
        accessorKey: "duration_p95_ms",
        header: t`P95 duration`,
        meta: { align: "right" },
        cell: ({ row }) => formatDurationMs(row.original.duration_p95_ms, locale),
      },
    );

    if (scope === "organization") {
      cols.push({
        accessorKey: "active_seats",
        header: t`Active seats`,
        meta: { align: "right" },
        cell: ({ row }) => formatInt(row.original.active_seats, locale),
      });
    }

    return cols;
  }, [scope, locale, t]);

  return (
    <Frame spacing="sm">
      <FrameHeader>
        <FrameTitle className="text-h3 font-heading font-medium text-foreground">
          <Trans>Tools, skills, viewers, and compute adapters</Trans>
        </FrameTitle>
      </FrameHeader>
      <FramePanel>
        <DataGrid
          data={rows}
          columns={columns}
          isLoading={isLoading}
          emptyHeading={t`No capability invocations in this window`}
          emptyDescription={t`Registered tools, skills, format viewers, and compute adapters will be counted here without recording user data.`}
          onRowClick={onSelectCapability}
          selectedRowKey={selectedKey}
          getRowKey={(r) => capabilityRowKey(r)}
          initialSorting={[{ id: "invocations", desc: true }]}
        />
      </FramePanel>
    </Frame>
  );
}
