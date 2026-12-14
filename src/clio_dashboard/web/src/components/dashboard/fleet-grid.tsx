import { useMemo } from "react";
import { Trans, useLingui } from "@lingui/react/macro";
import type { ColumnDef } from "@tanstack/react-table";
import type {
  FleetClientRow,
  RolloutRing,
  RolloutRingSummary,
  RuntimePosture,
} from "@/api/contracts";
import {
  formatBytes,
  formatDurationMs,
  formatInt,
  formatPercent,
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

interface FleetGridProps {
  clients: FleetClientRow[];
  rollouts: RolloutRingSummary[];
  isLoading: boolean;
  locale: string;
  selectedKey: string | null;
  onSelectClient: (row: FleetClientRow) => void;
}

export function fleetRowKey(row: FleetClientRow): string {
  return `client:${row.seat_id}`;
}

export function FleetGrid({
  clients,
  rollouts,
  isLoading,
  locale,
  selectedKey,
  onSelectClient,
}: FleetGridProps) {
  const { t } = useLingui();

  const ringLabel = (ring: RolloutRing): string => {
    switch (ring) {
      case "canary":
        return t`Canary`;
      case "pilot":
        return t`Pilot`;
      case "general":
        return t`General`;
    }
  };

  const postureLabel = (posture: RuntimePosture): string => {
    switch (posture) {
      case "healthy":
        return t`Healthy`;
      case "degraded":
        return t`Degraded`;
      case "error":
        return t`Error`;
    }
  };

  const rolloutColumns = useMemo<ColumnDef<RolloutRingSummary, unknown>[]>(
    () => [
      {
        accessorKey: "rollout_ring",
        header: t`Ring`,
        cell: ({ row }) => (
          <span className="font-medium text-foreground">
            {ringLabel(row.original.rollout_ring)}
          </span>
        ),
      },
      {
        accessorKey: "client_version",
        header: t`Version`,
        cell: ({ row }) => (
          <span className="font-mono text-meta text-foreground">
            {row.original.client_version}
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
        accessorKey: "success_rate",
        header: t`Success rate`,
        cell: ({ row }) =>
          row.original.success_rate !== null ? (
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
          ) : (
            <span className="text-muted-foreground">—</span>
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
      {
        accessorKey: "degraded_hosts",
        header: t`Degraded hosts`,
        meta: { align: "right" },
        cell: ({ row }) =>
          row.original.degraded_hosts > 0 ? (
            <span className="text-warning font-medium">
              {formatInt(row.original.degraded_hosts, locale)}
            </span>
          ) : (
            <span className="text-muted-foreground">0</span>
          ),
      },
      {
        accessorKey: "policy_drift_count",
        header: t`Policy drift`,
        meta: { align: "right" },
        cell: ({ row }) =>
          row.original.policy_drift_count > 0 ? (
            <span className="text-destructive-text font-medium">
              {formatInt(row.original.policy_drift_count, locale)}
            </span>
          ) : (
            <span className="text-muted-foreground">0</span>
          ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [locale, t],
  );

  const clientColumns = useMemo<ColumnDef<FleetClientRow, unknown>[]>(
    () => [
      {
        accessorKey: "seat_id",
        header: t`Seat`,
        cell: ({ row }) => (
          <div className="flex flex-col min-w-0 max-w-[180px]">
            <span className="font-mono text-meta font-medium text-foreground truncate">
              {row.original.seat_id}
            </span>
            <span className="text-caption text-muted-foreground truncate">
              {row.original.org_unit || "—"}
            </span>
          </div>
        ),
      },
      {
        accessorKey: "client_version",
        header: t`Version`,
        cell: ({ row }) => (
          <div className="flex flex-col">
            <span className="font-mono text-meta text-foreground">
              {row.original.client_version}
            </span>
            <span className="text-caption text-muted-foreground">
              {row.original.os_type} {row.original.host_arch}
            </span>
          </div>
        ),
      },
      {
        accessorKey: "rollout_ring",
        header: t`Ring`,
        cell: ({ row }) => (
          <span className="text-meta text-foreground">
            {ringLabel(row.original.rollout_ring)}
          </span>
        ),
      },
      {
        accessorKey: "policy_drift",
        header: t`Policy`,
        cell: ({ row }) => (
          <StatusIndicator
            tone={row.original.policy_drift ? "degraded" : "healthy"}
            label={
              row.original.policy_drift
                ? t`Drifted`
                : row.original.policy_profile_id || t`Aligned`
            }
          />
        ),
      },
      {
        accessorKey: "sandbox_posture",
        header: t`Sandbox`,
        cell: ({ row }) => (
          <StatusIndicator
            tone={row.original.sandbox_posture}
            label={postureLabel(row.original.sandbox_posture)}
          />
        ),
      },
      {
        accessorKey: "clio_core_posture",
        header: t`Storage`,
        cell: ({ row }) => (
          <StatusIndicator
            tone={row.original.clio_core_posture}
            label={postureLabel(row.original.clio_core_posture)}
          />
        ),
      },
      {
        accessorKey: "spool_queued_bytes",
        header: t`Spool`,
        meta: { align: "right" },
        cell: ({ row }) => formatBytes(row.original.spool_queued_bytes, locale),
      },
      {
        accessorKey: "turns_in_window",
        header: t`Turns`,
        meta: { align: "right" },
        cell: ({ row }) => formatInt(row.original.turns_in_window, locale),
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
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [locale, t],
  );

  return (
    <div className="flex flex-col gap-4">
      <Frame spacing="sm">
        <FrameHeader>
          <FrameTitle className="text-h3 font-heading font-medium text-foreground">
            <Trans>Rollout rings and release health</Trans>
          </FrameTitle>
        </FrameHeader>
        <FramePanel>
          <DataGrid
            data={rollouts}
            columns={rolloutColumns}
            isLoading={isLoading}
            emptyHeading={t`No rollout rings reported`}
            emptyDescription={t`Enrolled clients report their version and rollout ring automatically on startup and turn completion.`}
            initialSorting={[{ id: "active_seats", desc: true }]}
          />
        </FramePanel>
      </Frame>

      <Frame spacing="sm">
        <FrameHeader>
          <FrameTitle className="text-h3 font-heading font-medium text-foreground">
            <Trans>Enrolled seats, policy alignment, and runtime posture</Trans>
          </FrameTitle>
        </FrameHeader>
        <FramePanel>
          <DataGrid
            data={clients}
            columns={clientColumns}
            isLoading={isLoading}
            emptyHeading={t`No enrolled clients in this window`}
            emptyDescription={t`Clients configured to export OTLP telemetry to this Hub will appear here by pseudonymous seat ID.`}
            onRowClick={onSelectClient}
            selectedRowKey={selectedKey}
            getRowKey={(r) => fleetRowKey(r)}
            initialSorting={[{ id: "last_seen_at", desc: true }]}
          />
        </FramePanel>
      </Frame>
    </div>
  );
}
