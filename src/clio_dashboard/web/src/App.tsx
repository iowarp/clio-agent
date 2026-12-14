import { useEffect, useMemo, useState } from "react";
import { useLingui } from "@lingui/react/macro";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import {
  fetchCapabilities,
  fetchClients,
  fetchCohorts,
  fetchConsoleBudgets,
  fetchConsoleSettings,
  fetchFailures,
  fetchModels,
  fetchPreviousOrgSummary,
  fetchRollouts,
  fetchSummary,
  fetchTimeseries,
  TelemetryApiError,
} from "@/api/client";
import type {
  ConsoleBudgetsConfig,
  ConsolePageId,
  TelemetryQueryFilters,
  TimeWindowPreset,
} from "@/api/contracts";
import { ConsoleSidebar } from "@/components/console/console-sidebar";
import { ConsoleTopbar } from "@/components/console/console-topbar";
import { TeamDetailSheet } from "@/components/console/team-detail-sheet";
import { Button } from "@/components/ui/button";
import type { DashboardLocale } from "@/i18n";
import { buildAttentionItems, enrichTeams } from "@/lib/org-metrics";
import { BudgetsPage } from "@/pages/budgets-page";
import { CapabilitiesPage } from "@/pages/capabilities-page";
import { FleetPage } from "@/pages/fleet-page";
import { ModelsPage } from "@/pages/models-page";
import { OverviewPage } from "@/pages/overview-page";
import { ReliabilityPage } from "@/pages/reliability-page";
import { SettingsPage } from "@/pages/settings-page";
import { TeamsPage } from "@/pages/teams-page";
import { useTheme } from "@/theme/use-theme";

const VALID_PAGES: ConsolePageId[] = [
  "overview",
  "teams",
  "models",
  "capabilities",
  "reliability",
  "fleet",
  "budgets",
  "settings",
];

const VALID_WINDOWS: TimeWindowPreset[] = ["24h", "7d", "30d", "90d"];

function readInitialUrlState(): {
  page: ConsolePageId;
  window: TimeWindowPreset;
  orgUnit: string;
  errorCode: string;
} {
  try {
    const params = new URLSearchParams(window.location.search);
    const p = params.get("page") as ConsolePageId | null;
    const w = params.get("window") as TimeWindowPreset | null;
    return {
      page: p && VALID_PAGES.includes(p) ? p : "overview",
      window: w && VALID_WINDOWS.includes(w) ? w : "30d",
      orgUnit: params.get("org_unit") ?? "",
      errorCode: params.get("error_code") ?? "",
    };
  } catch {
    return { page: "overview", window: "30d", orgUnit: "", errorCode: "" };
  }
}

interface AppProps {
  locale: DashboardLocale;
  onLocaleChange: (next: DashboardLocale) => void;
}

export function App({ locale, onLocaleChange }: AppProps) {
  const { t } = useLingui();
  const { theme, toggleTheme } = useTheme();
  const queryClient = useQueryClient();

  const initial = useMemo(() => readInitialUrlState(), []);
  const [activePage, setActivePage] = useState<ConsolePageId>(initial.page);
  const [windowPreset, setWindowPreset] = useState<TimeWindowPreset>(
    initial.window,
  );
  const [orgUnitFilter, setOrgUnitFilter] = useState<string>(initial.orgUnit);
  const [errorCodeFilter, setErrorCodeFilter] = useState<string>(
    initial.errorCode,
  );
  const [sheetTeamId, setSheetTeamId] = useState<string | null>(null);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  // Sync navigation & active filters to the URL query string.
  useEffect(() => {
    try {
      const url = new URL(window.location.href);
      url.searchParams.set("page", activePage);
      url.searchParams.set("window", windowPreset);
      if (orgUnitFilter) url.searchParams.set("org_unit", orgUnitFilter);
      else url.searchParams.delete("org_unit");
      if (errorCodeFilter) url.searchParams.set("error_code", errorCodeFilter);
      else url.searchParams.delete("error_code");
      window.history.replaceState({}, "", url.toString());
    } catch {
      // Ignore history errors.
    }
  }, [activePage, windowPreset, orgUnitFilter, errorCodeFilter]);

  const filters: TelemetryQueryFilters = useMemo(
    () => ({
      window: windowPreset,
      orgUnit: orgUnitFilter || undefined,
      errorCode: errorCodeFilter || undefined,
    }),
    [windowPreset, orgUnitFilter, errorCodeFilter],
  );

  // Unfiltered org-level cohort filters for pinned sidebar teams.
  const orgWideFilters: TelemetryQueryFilters = useMemo(
    () => ({ window: windowPreset }),
    [windowPreset],
  );

  const summaryQ = useQuery({
    queryKey: ["org-summary", filters],
    queryFn: () => fetchSummary("organization", filters),
  });

  const prevSummaryQ = useQuery({
    queryKey: ["org-summary-prev", filters],
    queryFn: () => fetchPreviousOrgSummary(filters),
  });

  const timeseriesQ = useQuery({
    queryKey: ["org-timeseries", filters],
    queryFn: () => fetchTimeseries("organization", filters),
  });

  const cohortsQ = useQuery({
    queryKey: ["org-cohorts", orgWideFilters],
    queryFn: () => fetchCohorts(orgWideFilters),
  });

  const modelsQ = useQuery({
    queryKey: ["org-models", filters],
    queryFn: () => fetchModels("organization", filters),
  });

  const allModelsQ = useQuery({
    queryKey: ["org-models-all", orgWideFilters],
    queryFn: () => fetchModels("organization", orgWideFilters),
  });

  const capabilitiesQ = useQuery({
    queryKey: ["org-capabilities", filters],
    queryFn: () => fetchCapabilities("organization", filters),
  });

  const failuresQ = useQuery({
    queryKey: ["org-failures", filters],
    queryFn: () => fetchFailures("organization", filters),
  });

  const clientsQ = useQuery({
    queryKey: ["org-clients", orgWideFilters],
    queryFn: () => fetchClients(orgWideFilters),
  });

  const rolloutsQ = useQuery({
    queryKey: ["org-rollouts", orgWideFilters],
    queryFn: () => fetchRollouts(orgWideFilters),
  });

  const settingsQ = useQuery({
    queryKey: ["org-console-settings"],
    queryFn: fetchConsoleSettings,
  });

  const budgetsQ = useQuery({
    queryKey: ["org-console-budgets"],
    queryFn: fetchConsoleBudgets,
  });

  const budgets: ConsoleBudgetsConfig = useMemo(
    () =>
      budgetsQ.data ?? {
        currency: "USD",
        period: "monthly",
        org_monthly_budget_usd: 0,
        org_licensed_seats: 0,
        default_alert_threshold_pct: 85,
        teams: [],
        updated_at: null,
      },
    [budgetsQ.data],
  );

  const enrichedTeams = useMemo(
    () =>
      enrichTeams(
        cohortsQ.data ?? [],
        allModelsQ.data ?? modelsQ.data ?? [],
        clientsQ.data ?? [],
        failuresQ.data ?? [],
        budgets,
        windowPreset,
      ),
    [
      cohortsQ.data,
      allModelsQ.data,
      modelsQ.data,
      clientsQ.data,
      failuresQ.data,
      budgets,
      windowPreset,
    ],
  );

  const visibleTeams = useMemo(
    () =>
      orgUnitFilter
        ? enrichedTeams.filter((row) => row.org_unit === orgUnitFilter)
        : enrichedTeams,
    [enrichedTeams, orgUnitFilter],
  );

  const visibleClients = useMemo(
    () =>
      orgUnitFilter
        ? (clientsQ.data ?? []).filter((c) => c.org_unit === orgUnitFilter)
        : (clientsQ.data ?? []),
    [clientsQ.data, orgUnitFilter],
  );

  const attentionItems = useMemo(
    () =>
      buildAttentionItems(
        visibleTeams,
        failuresQ.data ?? [],
        visibleClients,
        summaryQ.data ?? null,
        settingsQ.data ?? null,
      ),
    [
      visibleTeams,
      failuresQ.data,
      visibleClients,
      summaryQ.data,
      settingsQ.data,
    ],
  );

  const selectedSheetTeam = useMemo(
    () =>
      sheetTeamId
        ? enrichedTeams.find((row) => row.org_unit === sheetTeamId) ?? null
        : null,
    [enrichedTeams, sheetTeamId],
  );

  const isRefreshing =
    summaryQ.isFetching ||
    timeseriesQ.isFetching ||
    modelsQ.isFetching ||
    cohortsQ.isFetching;

  const handleRefresh = () => {
    void queryClient.invalidateQueries();
  };

  const handleNavigate = (
    page: ConsolePageId,
    nextFilters?: { orgUnit?: string; errorCode?: string },
  ) => {
    setActivePage(page);
    if (nextFilters?.orgUnit !== undefined) {
      setOrgUnitFilter(nextFilters.orgUnit);
    }
    if (nextFilters?.errorCode !== undefined) {
      setErrorCodeFilter(nextFilters.errorCode);
    }
  };

  const ingestActive = Boolean(
    settingsQ.data?.last_received_at ||
      (summaryQ.data && summaryQ.data.total_turns > 0),
  );

  const primaryError = summaryQ.error as TelemetryApiError | Error | null;

  return (
    <div className="flex min-h-screen bg-background text-foreground">
      <ConsoleSidebar
        activePage={activePage}
        onSelectPage={setActivePage}
        pinnedTeams={enrichedTeams}
        selectedTeam={sheetTeamId}
        onSelectTeam={(orgUnit) => setSheetTeamId(orgUnit)}
        attentionCount={attentionItems.length}
        ingestActive={ingestActive}
        mobileOpen={mobileNavOpen}
        onCloseMobile={() => setMobileNavOpen(false)}
      />

      <div className="flex min-w-0 flex-1 flex-col">
        <ConsoleTopbar
          activePage={activePage}
          activeOrgUnit={orgUnitFilter || undefined}
          onClearOrgUnit={() => setOrgUnitFilter("")}
          window={windowPreset}
          onWindowChange={setWindowPreset}
          onRefresh={handleRefresh}
          isRefreshing={isRefreshing}
          locale={locale}
          onLocaleChange={onLocaleChange}
          theme={theme}
          onToggleTheme={toggleTheme}
          onOpenMobileNav={() => setMobileNavOpen(true)}
        />

        <main className="mx-auto w-full max-w-[1440px] flex-1 px-4 py-5 sm:px-6">
          {primaryError ? (
            <div
              role="alert"
              className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-status-error/40 bg-status-error/10 px-4 py-3 text-ui"
            >
              <div className="flex items-center gap-2.5 min-w-0">
                <AlertTriangle
                  className="size-4 shrink-0 text-status-error"
                  aria-hidden="true"
                />
                <span className="text-foreground">
                  {t`Unable to load organization telemetry: ${primaryError.message}`}
                </span>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={handleRefresh}
              >
                {t`Retry`}
              </Button>
            </div>
          ) : null}

          {activePage === "overview" ? (
            <OverviewPage
              summary={summaryQ.data ?? null}
              previousSummary={prevSummaryQ.data ?? null}
              timeseries={timeseriesQ.data ?? []}
              teams={visibleTeams}
              models={modelsQ.data ?? []}
              clients={visibleClients}
              rollouts={rolloutsQ.data ?? []}
              failures={failuresQ.data ?? []}
              budgets={budgets}
              attentionItems={attentionItems}
              window={windowPreset}
              isLoading={summaryQ.isLoading}
              onNavigate={handleNavigate}
              onSelectTeam={(orgUnit) => setSheetTeamId(orgUnit)}
            />
          ) : null}

          {activePage === "teams" ? (
            <TeamsPage
              teams={visibleTeams}
              isLoading={cohortsQ.isLoading}
              selectedTeam={sheetTeamId}
              onSelectTeam={(orgUnit) => setSheetTeamId(orgUnit)}
            />
          ) : null}

          {activePage === "models" ? (
            <ModelsPage
              models={modelsQ.data ?? []}
              timeseries={timeseriesQ.data ?? []}
              window={windowPreset}
              isLoading={modelsQ.isLoading}
            />
          ) : null}

          {activePage === "capabilities" ? (
            <CapabilitiesPage
              capabilities={capabilitiesQ.data ?? []}
              isLoading={capabilitiesQ.isLoading}
            />
          ) : null}

          {activePage === "reliability" ? (
            <ReliabilityPage
              failures={failuresQ.data ?? []}
              timeseries={timeseriesQ.data ?? []}
              window={windowPreset}
              errorCodeFilter={errorCodeFilter}
              onErrorCodeChange={setErrorCodeFilter}
              isLoading={failuresQ.isLoading}
            />
          ) : null}

          {activePage === "fleet" ? (
            <FleetPage
              clients={visibleClients}
              rollouts={rolloutsQ.data ?? []}
              isLoading={clientsQ.isLoading}
            />
          ) : null}

          {activePage === "budgets" ? (
            <BudgetsPage
              budgets={budgets}
              teams={enrichedTeams}
              totalSpend={summaryQ.data?.estimated_cost_usd ?? 0}
              timeseries={timeseriesQ.data ?? []}
              window={windowPreset}
              onBudgetsSaved={(updated) => {
                queryClient.setQueryData(["org-console-budgets"], updated);
              }}
            />
          ) : null}

          {activePage === "settings" ? (
            <SettingsPage settings={settingsQ.data ?? null} />
          ) : null}
        </main>
      </div>

      <TeamDetailSheet
        team={selectedSheetTeam}
        onClose={() => setSheetTeamId(null)}
        onFilterToTeam={(orgUnit) => setOrgUnitFilter(orgUnit)}
        models={allModelsQ.data ?? modelsQ.data ?? []}
        capabilities={capabilitiesQ.data ?? []}
        clients={clientsQ.data ?? []}
        failures={failuresQ.data ?? []}
      />
    </div>
  );
}
