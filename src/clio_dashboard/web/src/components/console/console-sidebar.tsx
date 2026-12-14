import { useLingui } from "@lingui/react/macro";
import {
  Activity,
  Cpu,
  Layers,
  LayoutDashboard,
  Server,
  Settings,
  ShieldAlert,
  Users,
  Wallet,
  X,
} from "lucide-react";
import type { ConsolePageId } from "@/api/contracts";
import type { EnrichedTeamRow } from "@/lib/org-metrics";
import { cn } from "@/lib/utils";

interface ConsoleSidebarProps {
  activePage: ConsolePageId;
  onSelectPage: (page: ConsolePageId) => void;
  pinnedTeams: EnrichedTeamRow[];
  selectedTeam: string | null;
  onSelectTeam: (orgUnit: string) => void;
  attentionCount: number;
  ingestActive: boolean;
  mobileOpen: boolean;
  onCloseMobile: () => void;
}

export function ConsoleSidebar({
  activePage,
  onSelectPage,
  pinnedTeams,
  selectedTeam,
  onSelectTeam,
  attentionCount,
  ingestActive,
  mobileOpen,
  onCloseMobile,
}: ConsoleSidebarProps) {
  const { t } = useLingui();

  const groups: Array<{
    label: string;
    items: Array<{
      id: ConsolePageId;
      label: string;
      icon: typeof LayoutDashboard;
      badge?: number;
    }>;
  }> = [
    {
      label: t`Monitor`,
      items: [
        { id: "overview", label: t`Overview`, icon: LayoutDashboard },
        { id: "teams", label: t`Teams`, icon: Users },
        { id: "models", label: t`Models & providers`, icon: Cpu },
        { id: "capabilities", label: t`Capabilities`, icon: Layers },
      ],
    },
    {
      label: t`Operations`,
      items: [
        {
          id: "reliability",
          label: t`Reliability`,
          icon: ShieldAlert,
          badge: attentionCount > 0 ? attentionCount : undefined,
        },
        { id: "fleet", label: t`Fleet`, icon: Server },
      ],
    },
    {
      label: t`Governance`,
      items: [
        { id: "budgets", label: t`Budgets & alerts`, icon: Wallet },
        { id: "settings", label: t`Settings`, icon: Settings },
      ],
    },
  ];

  const handleNav = (id: ConsolePageId) => {
    onSelectPage(id);
    onCloseMobile();
  };

  const navBody = (
    <div className="flex h-full w-full flex-col bg-sidebar text-sidebar-foreground">
      <div className="flex items-center justify-between gap-2 px-4 py-4 border-b border-sidebar-border">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground">
            <Activity className="size-4" aria-hidden="true" />
          </div>
          <div className="min-w-0">
            <div className="truncate text-meta font-semibold tracking-tight text-foreground">
              {t`CLIO Console`}
            </div>
            <div className="flex items-center gap-1.5 text-caption text-muted-foreground">
              <span
                className={cn(
                  "size-1.5 rounded-full shrink-0",
                  ingestActive ? "bg-status-ok" : "bg-status-warn",
                )}
              />
              <span className="truncate">
                {ingestActive ? t`OTLP connected` : t`Awaiting OTLP`}
              </span>
            </div>
          </div>
        </div>
        <button
          type="button"
          onClick={onCloseMobile}
          aria-label={t`Close navigation`}
          className="lg:hidden cursor-pointer rounded-md p-1.5 text-muted-foreground hover:bg-hover hover:text-foreground"
        >
          <X className="size-4" />
        </button>
      </div>

      <nav
        aria-label={t`Console sections`}
        className="flex-1 overflow-y-auto px-3 py-3 space-y-5"
      >
        {groups.map((group) => (
          <div key={group.label} className="space-y-1">
            <div className="px-2.5 text-[11px] font-medium uppercase tracking-wider text-muted-foreground/80">
              {group.label}
            </div>
            <ul className="space-y-0.5">
              {group.items.map((item) => {
                const Icon = item.icon;
                const isActive = activePage === item.id;
                return (
                  <li key={item.id}>
                    <button
                      type="button"
                      onClick={() => handleNav(item.id)}
                      aria-current={isActive ? "page" : undefined}
                      className={cn(
                        "flex w-full cursor-pointer items-center justify-between gap-2 rounded-md px-2.5 py-2 text-ui transition-colors",
                        isActive
                          ? "bg-accent text-foreground font-medium"
                          : "text-muted-foreground hover:bg-hover hover:text-foreground",
                      )}
                    >
                      <span className="flex items-center gap-2.5 min-w-0">
                        <Icon className="size-4 shrink-0" aria-hidden="true" />
                        <span className="truncate">{item.label}</span>
                      </span>
                      {item.badge !== undefined ? (
                        <span className="rounded-full bg-status-warn/20 px-1.5 py-0.5 text-[11px] font-medium tabular-nums text-status-warn">
                          {item.badge}
                        </span>
                      ) : null}
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}

        {pinnedTeams.length > 0 ? (
          <div className="space-y-1.5 border-t border-sidebar-border pt-4">
            <div className="px-2.5 text-[11px] font-medium uppercase tracking-wider text-muted-foreground/80">
              {t`Pinned teams`}
            </div>
            <ul className="space-y-0.5">
              {pinnedTeams.slice(0, 7).map((team) => {
                const isPicked = selectedTeam === team.org_unit;
                const dotColor =
                  team.health === "critical"
                    ? "bg-status-error"
                    : team.health === "warning"
                      ? "bg-status-warn"
                      : "bg-status-ok";
                return (
                  <li key={team.org_unit}>
                    <button
                      type="button"
                      onClick={() => {
                        onSelectTeam(team.org_unit);
                        onCloseMobile();
                      }}
                      className={cn(
                        "flex w-full cursor-pointer items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-ui transition-colors",
                        isPicked
                          ? "bg-accent text-foreground font-medium"
                          : "text-muted-foreground hover:bg-hover hover:text-foreground",
                      )}
                    >
                      <span className="flex items-center gap-2 min-w-0">
                        <span
                          className={cn("size-2 rounded-full shrink-0", dotColor)}
                          aria-hidden="true"
                        />
                        <span className="truncate">{team.org_unit}</span>
                      </span>
                      <span className="text-caption tabular-nums text-muted-foreground shrink-0">
                        {team.budget_utilization_pct !== null
                          ? `${Math.round(team.budget_utilization_pct)}%`
                          : team.active_seats}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}
      </nav>
    </div>
  );

  return (
    <>
      <aside className="hidden lg:flex lg:w-60 lg:shrink-0 lg:self-stretch bg-sidebar text-sidebar-foreground border-r border-sidebar-border">
        <div className="sticky top-0 flex h-screen w-full flex-col">
          {navBody}
        </div>
      </aside>

      {mobileOpen ? (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <button
            type="button"
            aria-label={t`Close navigation`}
            onClick={onCloseMobile}
            className="fixed inset-0 bg-foreground/25 backdrop-blur-[1px]"
          />
          <aside className="relative z-10 w-64 max-w-[85vw] h-full border-r border-sidebar-border shadow-xl">
            {navBody}
          </aside>
        </div>
      ) : null}
    </>
  );
}
