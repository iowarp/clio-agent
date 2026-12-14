import { useLingui } from "@lingui/react/macro";
import {
  ChevronRight,
  Menu,
  Moon,
  RefreshCw,
  Sun,
  X,
} from "lucide-react";
import type { ConsolePageId, TimeWindowPreset } from "@/api/contracts";
import { HintTooltip } from "@/components/shared/hint-tooltip";
import { Button } from "@/components/ui/button";
import { type DashboardLocale, SUPPORTED_LOCALES } from "@/i18n";
import type { DashboardTheme } from "@/theme/use-theme";
import { cn } from "@/lib/utils";

interface ConsoleTopbarProps {
  activePage: ConsolePageId;
  activeOrgUnit?: string;
  onClearOrgUnit: () => void;
  window: TimeWindowPreset;
  onWindowChange: (w: TimeWindowPreset) => void;
  onRefresh: () => void;
  isRefreshing: boolean;
  locale: DashboardLocale;
  onLocaleChange: (loc: DashboardLocale) => void;
  theme: DashboardTheme;
  onToggleTheme: () => void;
  onOpenMobileNav: () => void;
}

const WINDOWS: TimeWindowPreset[] = ["24h", "7d", "30d", "90d"];

export function ConsoleTopbar({
  activePage,
  activeOrgUnit,
  onClearOrgUnit,
  window: activeWindow,
  onWindowChange,
  onRefresh,
  isRefreshing,
  locale,
  onLocaleChange,
  theme,
  onToggleTheme,
  onOpenMobileNav,
}: ConsoleTopbarProps) {
  const { t } = useLingui();

  const pageLabels: Record<ConsolePageId, string> = {
    overview: t`Overview`,
    teams: t`Teams`,
    models: t`Models & providers`,
    capabilities: t`Capabilities`,
    reliability: t`Reliability`,
    fleet: t`Fleet`,
    budgets: t`Budgets & alerts`,
    settings: t`Settings`,
  };

  return (
    <header className="sticky top-0 z-30 border-b border-border bg-background/95 backdrop-blur-sm">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
        <div className="flex items-center gap-2 min-w-0">
          <button
            type="button"
            onClick={onOpenMobileNav}
            aria-label={t`Open navigation`}
            className="lg:hidden cursor-pointer rounded-md border border-border bg-card p-1.5 text-foreground hover:bg-hover"
          >
            <Menu className="size-4" />
          </button>

          <nav
            aria-label={t`Breadcrumb`}
            className="flex items-center gap-1.5 text-ui min-w-0"
          >
            <span className="hidden sm:inline text-muted-foreground">
              {t`Organization`}
            </span>
            <ChevronRight
              className="hidden sm:inline size-3.5 text-muted-foreground/70 shrink-0"
              aria-hidden="true"
            />
            <span className="font-semibold text-foreground truncate">
              {pageLabels[activePage]}
            </span>
            {activeOrgUnit ? (
              <>
                <ChevronRight
                  className="size-3.5 text-muted-foreground/70 shrink-0"
                  aria-hidden="true"
                />
                <button
                  type="button"
                  onClick={onClearOrgUnit}
                  className="inline-flex cursor-pointer items-center gap-1 rounded-full bg-accent px-2 py-0.5 text-caption font-medium text-foreground hover:bg-hover"
                >
                  <span className="truncate max-w-32">{activeOrgUnit}</span>
                  <X className="size-3 shrink-0" aria-hidden="true" />
                </button>
              </>
            ) : null}
          </nav>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label={t`Time window`}
            className="inline-flex items-center rounded-lg border border-border bg-card p-0.5"
          >
            {WINDOWS.map((w) => (
              <button
                key={w}
                type="button"
                onClick={() => onWindowChange(w)}
                aria-pressed={activeWindow === w}
                className={cn(
                  "cursor-pointer rounded-md px-2.5 py-1 text-caption font-medium transition-colors",
                  activeWindow === w
                    ? "bg-primary text-primary-foreground"
                    : "text-muted-foreground hover:bg-hover hover:text-foreground",
                )}
              >
                {w}
              </button>
            ))}
          </div>

          <HintTooltip label={t`Refresh telemetry`}>
            <Button
              type="button"
              variant="outline"
              size="icon-sm"
              onClick={onRefresh}
              aria-label={t`Refresh telemetry`}
            >
              <RefreshCw
                className={cn("size-3.5", isRefreshing && "animate-spin")}
              />
            </Button>
          </HintTooltip>

          <select
            aria-label={t`Language`}
            value={locale}
            onChange={(e) => onLocaleChange(e.target.value as DashboardLocale)}
            className="h-8 cursor-pointer rounded-md border border-border bg-card px-2 text-caption font-medium text-foreground hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {SUPPORTED_LOCALES.map((loc) => (
              <option key={loc} value={loc}>
                {loc.toUpperCase()}
              </option>
            ))}
          </select>

          <HintTooltip
            label={
              theme === "dark"
                ? t`Switch to light theme`
                : t`Switch to dark theme`
            }
          >
            <Button
              type="button"
              variant="outline"
              size="icon-sm"
              onClick={onToggleTheme}
              aria-label={t`Toggle color theme`}
            >
              {theme === "dark" ? (
                <Sun className="size-3.5" />
              ) : (
                <Moon className="size-3.5" />
              )}
            </Button>
          </HintTooltip>
        </div>
      </div>
    </header>
  );
}
