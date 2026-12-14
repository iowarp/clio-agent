import { useMemo, useState } from "react";
import { plural } from "@lingui/core/macro";
import { useLingui } from "@lingui/react/macro";
import type { ColumnDef } from "@tanstack/react-table";
import { Search } from "lucide-react";
import type { FleetClientRow, RolloutRingSummary } from "@/api/contracts";
import { PostureBadge } from "@/components/dashboard/posture-badge";
import { DataGrid } from "@/components/reui/data-grid";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatRelativeTime } from "@/lib/format";
import {
  summarizeClientVersions,
  summarizeReleaseGroups,
} from "@/lib/org-metrics";
import { cn } from "@/lib/utils";

interface FleetPageProps {
  clients: FleetClientRow[];
  rollouts: RolloutRingSummary[];
  isLoading: boolean;
}

export function FleetPage({ clients, isLoading }: FleetPageProps) {
  const { t } = useLingui();
  const [query, setQuery] = useState("");
  const [groupFilter, setGroupFilter] = useState("");

  const releaseGroups = useMemo(() => summarizeReleaseGroups(clients), [clients]);
  const clientVersions = useMemo(() => summarizeClientVersions(clients), [clients]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return clients.filter((c) => {
      if (groupFilter && c.rollout_ring !== groupFilter) return false;
      if (!q) return true;
      return (
        c.seat_id.toLowerCase().includes(q) ||
        c.org_unit.toLowerCase().includes(q) ||
        c.client_version.toLowerCase().includes(q)
      );
    });
  }, [clients, query, groupFilter]);

  const columns = useMemo<ColumnDef<FleetClientRow, unknown>[]>(
    () => [
      {
        accessorKey: "seat_id",
        header: t`Seat ID`,
        cell: ({ row }) => (
          <div>
            <div className="font-mono text-ui font-medium text-foreground">
              {row.original.seat_id}
            </div>
            <div className="text-caption text-muted-foreground">
              {row.original.os_type} ({row.original.host_arch})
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
        accessorKey: "client_version",
        header: t`Version`,
        cell: ({ row }) => (
          <div>
            <div className="font-mono text-ui text-foreground">
              {row.original.client_version}
            </div>
            <div className="capitalize text-caption text-muted-foreground">
              {row.original.rollout_ring}
            </div>
          </div>
        ),
      },
      {
        accessorKey: "policy_drift",
        header: t`Policy`,
        cell: ({ row }) =>
          row.original.policy_drift ? (
            <span className="inline-flex items-center rounded-full bg-status-warn/15 px-2 py-0.5 text-caption font-medium text-status-warn">
              {t`Drift (${row.original.policy_version})`}
            </span>
          ) : (
            <span className="inline-flex items-center rounded-full bg-status-ok/15 px-2 py-0.5 text-caption font-medium text-status-ok">
              {t`Compliant`}
            </span>
          ),
      },
      {
        accessorKey: "sandbox_posture",
        header: t`Posture`,
        cell: ({ row }) => {
          const worst =
            row.original.sandbox_posture === "error" ||
            row.original.clio_core_posture === "error" ||
            row.original.provenance_queue_posture === "error"
              ? "error"
              : row.original.sandbox_posture === "degraded" ||
                  row.original.clio_core_posture === "degraded" ||
                  row.original.provenance_queue_posture === "degraded"
                ? "degraded"
                : "healthy";
          return <PostureBadge posture={worst} />;
        },
      },
      {
        accessorKey: "turns_in_window",
        header: t`Turns`,
        meta: { align: "right" },
      },
      {
        accessorKey: "last_seen_at",
        header: t`Last check-in`,
        meta: { align: "right" },
        cell: ({ row }) => formatRelativeTime(row.original.last_seen_at),
      },
    ],
    [t],
  );

  return (
    <div className="flex flex-col gap-5">
      {clients.length > 0 ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader className="pb-2">
              <div className="flex items-center justify-between gap-2">
                <CardTitle className="text-heading font-semibold text-foreground">
                  {t`By release group`}
                </CardTitle>
                <span className="text-caption tabular-nums text-muted-foreground">
                  {plural(clients.length, {
                    one: "# seat total",
                    other: "# seats total",
                  })}
                </span>
              </div>
            </CardHeader>
            <CardContent className="space-y-2.5">
              {releaseGroups.map((g) => {
                const pct =
                  clients.length > 0 ? (g.active_seats / clients.length) * 100 : 0;
                return (
                  <div key={g.release_group} className="space-y-1">
                    <div className="flex items-center justify-between gap-2 text-caption">
                      <span className="flex items-center gap-2">
                        <span
                          className={cn(
                            "size-2 rounded-full shrink-0",
                            g.degraded_hosts > 0 || g.policy_drift_count > 0
                              ? "bg-status-warn"
                              : "bg-status-ok",
                          )}
                        />
                        <span className="capitalize font-medium text-foreground">
                          {g.release_group}
                        </span>
                      </span>
                      <span className="tabular-nums text-muted-foreground">
                        {plural(g.active_seats, {
                          one: "# seat",
                          other: "# seats",
                        })}{" "}
                        ({Math.round(pct)}%)
                      </span>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                      <div
                        className="h-full rounded-full bg-chart-1"
                        style={{ width: `${Math.max(3, pct)}%` }}
                      />
                    </div>
                  </div>
                );
              })}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <div className="flex items-center justify-between gap-2">
                <CardTitle className="text-heading font-semibold text-foreground">
                  {t`By CLIO version`}
                </CardTitle>
                <span className="text-caption tabular-nums text-muted-foreground">
                  {plural(clients.length, {
                    one: "# seat total",
                    other: "# seats total",
                  })}
                </span>
              </div>
            </CardHeader>
            <CardContent className="space-y-2.5">
              {clientVersions.map((v, idx) => {
                const pct =
                  clients.length > 0 ? (v.active_seats / clients.length) * 100 : 0;
                return (
                  <div key={v.client_version} className="space-y-1">
                    <div className="flex items-center justify-between gap-2 text-caption">
                      <span className="flex items-center gap-2">
                        <span
                          className={cn(
                            "size-2 rounded-full shrink-0",
                            idx === 0 ? "bg-status-ok" : "bg-status-warn",
                          )}
                        />
                        <span className="font-mono font-medium text-foreground">
                          {v.client_version}
                        </span>
                      </span>
                      <span className="tabular-nums text-muted-foreground">
                        {plural(v.active_seats, {
                          one: "# seat",
                          other: "# seats",
                        })}{" "}
                        ({Math.round(pct)}%)
                      </span>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                      <div
                        className={cn(
                          "h-full rounded-full",
                          idx === 0 ? "bg-chart-2" : "bg-status-warn",
                        )}
                        style={{ width: `${Math.max(3, pct)}%` }}
                      />
                    </div>
                  </div>
                );
              })}
            </CardContent>
          </Card>
        </div>
      ) : null}

      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <CardTitle className="text-heading font-semibold text-foreground">
              {t`Enrolled hosts & compliance`}
            </CardTitle>
            <div className="flex flex-wrap items-center gap-2">
              <select
                aria-label={t`Filter by release group`}
                value={groupFilter}
                onChange={(e) => setGroupFilter(e.target.value)}
                className="h-8 cursor-pointer rounded-md border border-border bg-card px-2.5 text-caption text-foreground"
              >
                <option value="">{t`All release groups`}</option>
                <option value="canary">{t`Canary`}</option>
                <option value="pilot">{t`Pilot`}</option>
                <option value="general">{t`General`}</option>
              </select>
              <div className="relative w-56">
                <Search
                  className="pointer-events-none absolute left-2.5 top-2.5 size-3.5 text-muted-foreground"
                  aria-hidden="true"
                />
                <input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder={t`Search seat or team...`}
                  aria-label={t`Search enrolled hosts`}
                  className="h-8 w-full rounded-md border border-border bg-background pl-8 pr-3 text-ui text-foreground placeholder:text-muted-foreground"
                />
              </div>
            </div>
          </div>
        </CardHeader>
        <CardContent>
          <DataGrid
            data={filtered}
            columns={columns}
            isLoading={isLoading}
            emptyHeading={t`No hosts match your filter`}
            emptyDescription={t`No enrolled clients reported in this time window.`}
            getRowKey={(row) => row.seat_id}
            initialSorting={[{ id: "turns_in_window", desc: true }]}
            renderExpandedRow={(row) => (
              <dl className="grid grid-cols-2 gap-3 text-caption sm:grid-cols-4">
                <div>
                  <dt className="text-muted-foreground">{t`Sandbox posture`}</dt>
                  <dd className="mt-1">
                    <PostureBadge posture={row.sandbox_posture} />
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">{t`Secret store / core`}</dt>
                  <dd className="mt-1">
                    <PostureBadge posture={row.clio_core_posture} />
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">{t`Telemetry queue`}</dt>
                  <dd className="mt-1">
                    <PostureBadge posture={row.provenance_queue_posture} />
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">{t`Policy profile`}</dt>
                  <dd className="mt-1 font-mono text-foreground">
                    {row.policy_profile_id} ({row.policy_version})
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
