import { useMemo, useState } from "react";
import { useLingui } from "@lingui/react/macro";
import type { ColumnDef } from "@tanstack/react-table";
import { Search } from "lucide-react";
import { PostureBadge } from "@/components/dashboard/posture-badge";
import { DataGrid } from "@/components/reui/data-grid";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  formatCompactNumber,
  formatCurrency,
  formatLatencyMs,
  formatPercent,
} from "@/lib/format";
import type { EnrichedTeamRow } from "@/lib/org-metrics";
import { cn } from "@/lib/utils";

interface TeamsPageProps {
  teams: EnrichedTeamRow[];
  isLoading: boolean;
  selectedTeam: string | null;
  onSelectTeam: (orgUnit: string) => void;
}

export function TeamsPage({
  teams,
  isLoading,
  selectedTeam,
  onSelectTeam,
}: TeamsPageProps) {
  const { t } = useLingui();
  const [query, setQuery] = useState("");

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return teams;
    return teams.filter((row) => row.org_unit.toLowerCase().includes(q));
  }, [teams, query]);

  const columns = useMemo<ColumnDef<EnrichedTeamRow, unknown>[]>(
    () => [
      {
        accessorKey: "org_unit",
        header: t`Team`,
        cell: ({ row }) => (
          <div className="flex items-center gap-2">
            <span
              className={cn(
                "size-2 rounded-full shrink-0",
                row.original.health === "critical"
                  ? "bg-status-error"
                  : row.original.health === "warning"
                    ? "bg-status-warn"
                    : "bg-status-ok",
              )}
              aria-hidden="true"
            />
            <span className="font-medium text-foreground">
              {row.original.org_unit}
            </span>
          </div>
        ),
      },
      {
        accessorKey: "active_seats",
        header: t`Active / Licensed`,
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="tabular-nums">
            {row.original.active_seats} / {row.original.licensed_seats}
          </span>
        ),
      },
      {
        accessorKey: "turns",
        header: t`Turns`,
        meta: { align: "right" },
        cell: ({ row }) => formatCompactNumber(row.original.turns),
      },
      {
        accessorKey: "estimated_cost_usd",
        header: t`Est. spend`,
        meta: { align: "right" },
        cell: ({ row }) => formatCurrency(row.original.estimated_cost_usd),
      },
      {
        accessorKey: "budget_utilization_pct",
        header: t`Budget used`,
        meta: { align: "right" },
        cell: ({ row }) => {
          const pct = row.original.budget_utilization_pct;
          if (pct === null) return "—";
          return (
            <span
              className={cn(
                "font-medium tabular-nums",
                pct >= 100
                  ? "text-status-error"
                  : pct >= row.original.alert_threshold_pct
                    ? "text-status-warn"
                    : "text-foreground",
              )}
            >
              {Math.round(pct)}%
            </span>
          );
        },
      },
      {
        accessorKey: "cache_hit_ratio",
        header: t`Cache hit`,
        meta: { align: "right" },
        cell: ({ row }) =>
          row.original.cache_hit_ratio !== null
            ? formatPercent(row.original.cache_hit_ratio)
            : "—",
      },
      {
        accessorKey: "turn_latency_p95_ms",
        header: t`P95 latency`,
        meta: { align: "right" },
        cell: ({ row }) =>
          row.original.turn_latency_p95_ms !== null
            ? formatLatencyMs(row.original.turn_latency_p95_ms)
            : "—",
      },
      {
        accessorKey: "success_rate",
        header: t`Success`,
        meta: { align: "right" },
        cell: ({ row }) => formatPercent(row.original.success_rate),
      },
      {
        accessorKey: "health",
        header: t`Status`,
        cell: ({ row }) => (
          <PostureBadge
            posture={
              row.original.health === "critical"
                ? "error"
                : row.original.health === "warning"
                  ? "degraded"
                  : "healthy"
            }
          />
        ),
      },
    ],
    [t],
  );

  return (
    <div className="flex flex-col gap-5">
      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <CardTitle className="text-heading font-semibold text-foreground">
              {t`Organization teams`}
            </CardTitle>
            <div className="relative w-full sm:w-64">
              <Search
                className="pointer-events-none absolute left-2.5 top-2.5 size-3.5 text-muted-foreground"
                aria-hidden="true"
              />
              <input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={t`Search teams...`}
                aria-label={t`Search teams`}
                className="h-8 w-full rounded-md border border-border bg-background pl-8 pr-3 text-ui text-foreground placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              />
            </div>
          </div>
        </CardHeader>
        <CardContent>
          <DataGrid
            data={filtered}
            columns={columns}
            isLoading={isLoading}
            emptyHeading={t`No teams match your filter`}
            emptyDescription={t`Try clearing the search box or widening the time window.`}
            onRowClick={(row) => onSelectTeam(row.org_unit)}
            selectedRowKey={selectedTeam}
            getRowKey={(row) => row.org_unit}
            initialSorting={[{ id: "estimated_cost_usd", desc: true }]}
          />
        </CardContent>
      </Card>
    </div>
  );
}
