import { useEffect, useMemo, useState } from "react";
import { Trans, useLingui } from "@lingui/react/macro";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import {
  fetchCapabilities,
  fetchClients,
  fetchCohorts,
  fetchFailures,
  fetchLocalStatus,
  fetchModels,
  fetchRollouts,
  fetchSummary,
  fetchTimeseries,
  probeOrgScope,
  TelemetryApiError,
} from "@/api/client";
import type {
  TelemetryQueryFilters,
  TelemetryScope,
  TimeWindowPreset,
} from "@/api/contracts";
import {
  CapabilitiesGrid,
  capabilityRowKey,
} from "@/components/dashboard/capabilities-grid";
import {
  DetailPane,
  type DetailSelection,
} from "@/components/dashboard/detail-pane";
import {
  failureRowKey,
  FailuresGrid,
} from "@/components/dashboard/failures-grid";
import { FleetGrid, fleetRowKey } from "@/components/dashboard/fleet-grid";
import { FilterToolbar } from "@/components/dashboard/filter-toolbar";
import { HeaderBar } from "@/components/dashboard/header-bar";
import { KpiStrip } from "@/components/dashboard/kpi-strip";
import {
  cohortRowKey,
  modelRowKey,
  ModelsGrid,
} from "@/components/dashboard/models-grid";
import { TrendCharts } from "@/components/dashboard/trend-charts";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { DashboardLocale } from "@/i18n";
import { useTheme } from "@/theme/use-theme";

type DashboardTab = "models" | "capabilities" | "failures" | "fleet";

interface AppProps {
  locale: DashboardLocale;
  onLocaleChange: (locale: DashboardLocale) => void;
}

function readInitialScope(): TelemetryScope {
  const params = new URLSearchParams(window.location.search);
  return params.get("scope") === "organization" ? "organization" : "local";
}

function readInitialTab(): DashboardTab {
  const params = new URLSearchParams(window.location.search);
  const raw = params.get("tab");
  if (
    raw === "models" ||
    raw === "capabilities" ||
    raw === "failures" ||
    raw === "fleet"
  ) {
    return raw;
  }
  return "models";
}

function readInitialWindow(): TimeWindowPreset {
  const params = new URLSearchParams(window.location.search);
  const raw = params.get("window");
  if (
    raw === "24h" ||
    raw === "7d" ||
    raw === "30d" ||
    raw === "90d" ||
    raw === "custom"
  ) {
    return raw;
  }
  return "24h";
}

function selectionKey(selection: DetailSelection | null): string | null {
  if (!selection) return null;
  switch (selection.kind) {
    case "model":
      return modelRowKey(selection.row);
    case "cohort":
      return cohortRowKey(selection.row);
    case "capability":
      return capabilityRowKey(selection.row);
    case "failure":
      return failureRowKey(selection.row);
    case "client":
      return fleetRowKey(selection.row);
  }
}

export function App({ locale, onLocaleChange }: AppProps) {
  const { t } = useLingui();
  const queryClient = useQueryClient();
  const { theme, toggleTheme } = useTheme();

  const [scope, setScope] = useState<TelemetryScope>(readInitialScope);
  const [tab, setTab] = useState<DashboardTab>(readInitialTab);
  const [filters, setFilters] = useState<TelemetryQueryFilters>({
    window: readInitialWindow(),
  });
  const [selection, setSelection] = useState<DetailSelection | null>(null);

  const statusQuery = useQuery({
    queryKey: ["telemetry", "local", "status"],
    queryFn: () => fetchLocalStatus(),
    staleTime: 30_000,
    retry: 1,
  });

  const orgProbeQuery = useQuery({
    queryKey: ["telemetry", "org", "probe"],
    queryFn: () => probeOrgScope(),
    staleTime: 60_000,
    retry: 0,
  });

  const orgAvailable = Boolean(orgProbeQuery.data);

  useEffect(() => {
    if (orgProbeQuery.isSuccess && !orgAvailable && scope === "organization") {
      setScope("local");
    }
  }, [orgProbeQuery.isSuccess, orgAvailable, scope]);

  useEffect(() => {
    if (scope === "local" && tab === "fleet") {
      setTab("models");
    }
  }, [scope, tab]);

  const summaryQuery = useQuery({
    queryKey: ["telemetry", scope, "summary", filters],
    queryFn: () => fetchSummary(scope, filters),
    staleTime: 15_000,
    retry: 1,
  });

  const timeseriesQuery = useQuery({
    queryKey: ["telemetry", scope, "timeseries", filters],
    queryFn: () => fetchTimeseries(scope, filters),
    staleTime: 15_000,
    retry: 1,
  });

  const modelsQuery = useQuery({
    queryKey: ["telemetry", scope, "models", filters],
    queryFn: () => fetchModels(scope, filters),
    staleTime: 15_000,
    retry: 1,
  });

  const cohortsQuery = useQuery({
    queryKey: ["telemetry", "organization", "cohorts", filters],
    queryFn: () => fetchCohorts(filters),
    enabled: scope === "organization",
    staleTime: 15_000,
    retry: 1,
  });

  const capabilitiesQuery = useQuery({
    queryKey: ["telemetry", scope, "capabilities", filters],
    queryFn: () => fetchCapabilities(scope, filters),
    staleTime: 15_000,
    retry: 1,
  });

  const failuresQuery = useQuery({
    queryKey: ["telemetry", scope, "failures", filters],
    queryFn: () => fetchFailures(scope, filters),
    staleTime: 15_000,
    retry: 1,
  });

  const clientsQuery = useQuery({
    queryKey: ["telemetry", "organization", "clients", filters],
    queryFn: () => fetchClients(filters),
    enabled: scope === "organization",
    staleTime: 15_000,
    retry: 1,
  });

  const rolloutsQuery = useQuery({
    queryKey: ["telemetry", "organization", "rollouts", filters],
    queryFn: () => fetchRollouts(filters),
    enabled: scope === "organization",
    staleTime: 15_000,
    retry: 1,
  });

  const filterOptions = useMemo(() => {
    const providers = new Set<string>();
    const models = new Set<string>();
    const cohorts = new Set<string>();
    const errorCodes = new Set<string>();

    for (const row of modelsQuery.data ?? []) {
      if (row.provider_id) providers.add(row.provider_id);
      if (row.model_id) models.add(row.model_id);
      if (row.org_unit) cohorts.add(row.org_unit);
    }
    for (const row of cohortsQuery.data ?? []) {
      if (row.org_unit) cohorts.add(row.org_unit);
    }
    for (const row of clientsQuery.data ?? []) {
      if (row.org_unit) cohorts.add(row.org_unit);
    }
    for (const row of failuresQuery.data ?? []) {
      if (row.error_code) errorCodes.add(row.error_code);
    }

    return {
      providers: Array.from(providers).sort(),
      models: Array.from(models).sort(),
      cohorts: Array.from(cohorts).sort(),
      errorCodes: Array.from(errorCodes).sort(),
    };
  }, [modelsQuery.data, cohortsQuery.data, clientsQuery.data, failuresQuery.data]);

  const isRefreshing =
    statusQuery.isFetching ||
    summaryQuery.isFetching ||
    timeseriesQuery.isFetching ||
    modelsQuery.isFetching ||
    capabilitiesQuery.isFetching ||
    failuresQuery.isFetching ||
    (scope === "organization" &&
      (cohortsQuery.isFetching ||
        clientsQuery.isFetching ||
        rolloutsQuery.isFetching));

  const primaryError =
    summaryQuery.error ??
    timeseriesQuery.error ??
    modelsQuery.error ??
    capabilitiesQuery.error ??
    failuresQuery.error;

  const errorMessage = primaryError
    ? primaryError instanceof TelemetryApiError
      ? `${primaryError.message} (${primaryError.code})`
      : primaryError instanceof Error
        ? primaryError.message
        : String(primaryError)
    : null;

  const handleRefresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["telemetry"] });
  };

  const handleResetFilters = () => {
    setFilters({ window: "24h" });
  };

  const handleScopeChange = (next: TelemetryScope) => {
    setScope(next);
    setSelection(null);
    if (next === "local") {
      setFilters((prev) => ({
        ...prev,
        orgUnit: undefined,
        rolloutRing: undefined,
      }));
    }
  };

  const selectedKey = selectionKey(selection);

  return (
    <div className="min-h-screen bg-background text-foreground flex flex-col">
      <HeaderBar
        scope={scope}
        orgAvailable={orgAvailable}
        onScopeChange={handleScopeChange}
        localStatus={statusQuery.data}
        theme={theme}
        onToggleTheme={toggleTheme}
        locale={locale}
        onLocaleChange={onLocaleChange}
        onRefresh={handleRefresh}
        isRefreshing={isRefreshing}
      />

      <main className="mx-auto w-full max-w-[1440px] flex-1 px-4 sm:px-6 py-5 flex flex-col gap-5">
        {errorMessage ? (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-lg border border-destructive/40 bg-destructive/10 px-4 py-3 text-meta text-destructive-text"
          >
            <AlertTriangle className="size-4 shrink-0 mt-0.5" aria-hidden="true" />
            <div className="flex flex-col gap-0.5 min-w-0">
              <span className="font-medium">
                <Trans>Telemetry endpoint unavailable</Trans>
              </span>
              <span className="text-caption break-words">{errorMessage}</span>
            </div>
          </div>
        ) : null}

        <FilterToolbar
          scope={scope}
          filters={filters}
          options={filterOptions}
          onChange={setFilters}
          onReset={handleResetFilters}
        />

        <KpiStrip
          scope={scope}
          summary={summaryQuery.data}
          points={timeseriesQuery.data ?? []}
          isLoading={summaryQuery.isLoading}
          locale={locale}
        />

        <TrendCharts
          points={timeseriesQuery.data ?? []}
          isLoading={timeseriesQuery.isLoading}
          locale={locale}
          windowPreset={filters.window}
        />

        <Tabs
          value={tab}
          onValueChange={(v) => {
            setTab(v as DashboardTab);
            setSelection(null);
          }}
          className="flex flex-col gap-4"
        >
          <TabsList className="w-full justify-start overflow-x-auto h-auto flex-wrap sm:flex-nowrap gap-1 bg-muted/60 p-1">
            <TabsTrigger value="models" className="cursor-pointer">
              {t`Cost & Models`}
            </TabsTrigger>
            <TabsTrigger value="capabilities" className="cursor-pointer">
              {t`Capabilities & Workloads`}
            </TabsTrigger>
            <TabsTrigger value="failures" className="cursor-pointer">
              {t`Reliability & Failures`}
            </TabsTrigger>
            {scope === "organization" ? (
              <TabsTrigger value="fleet" className="cursor-pointer">
                {t`Fleet & Rollouts`}
              </TabsTrigger>
            ) : null}
          </TabsList>

          <TabsContent value="models" className="mt-0">
            <ModelsGrid
              scope={scope}
              rows={modelsQuery.data ?? []}
              cohorts={cohortsQuery.data ?? []}
              isLoading={modelsQuery.isLoading}
              locale={locale}
              selectedKey={selectedKey}
              onSelectModel={(row) => setSelection({ kind: "model", row })}
              onSelectCohort={(row) => setSelection({ kind: "cohort", row })}
            />
          </TabsContent>

          <TabsContent value="capabilities" className="mt-0">
            <CapabilitiesGrid
              scope={scope}
              rows={capabilitiesQuery.data ?? []}
              isLoading={capabilitiesQuery.isLoading}
              locale={locale}
              selectedKey={selectedKey}
              onSelectCapability={(row) =>
                setSelection({ kind: "capability", row })
              }
            />
          </TabsContent>

          <TabsContent value="failures" className="mt-0">
            <FailuresGrid
              scope={scope}
              rows={failuresQuery.data ?? []}
              isLoading={failuresQuery.isLoading}
              locale={locale}
              selectedKey={selectedKey}
              onSelectFailure={(row) => setSelection({ kind: "failure", row })}
            />
          </TabsContent>

          {scope === "organization" ? (
            <TabsContent value="fleet" className="mt-0">
              <FleetGrid
                clients={clientsQuery.data ?? []}
                rollouts={rolloutsQuery.data ?? []}
                isLoading={clientsQuery.isLoading || rolloutsQuery.isLoading}
                locale={locale}
                selectedKey={selectedKey}
                onSelectClient={(row) => setSelection({ kind: "client", row })}
              />
            </TabsContent>
          ) : null}
        </Tabs>
      </main>

      <DetailPane
        scope={scope}
        selection={selection}
        onClose={() => setSelection(null)}
        locale={locale}
      />
    </div>
  );
}
