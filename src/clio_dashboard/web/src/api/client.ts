import type {
  CapabilityUsageRow,
  CohortUsageRow,
  FailureHotspotRow,
  FleetClientRow,
  ModelUsageRow,
  RolloutRingSummary,
  TelemetryQueryFilters,
  TelemetryScope,
  TelemetryStorageStatus,
  TelemetrySummary,
  TelemetryTimeseriesPoint,
} from "./contracts";

export class TelemetryApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "TelemetryApiError";
    this.status = status;
    this.code = code;
  }
}

function readAuthToken(): string | null {
  try {
    const params = new URLSearchParams(window.location.search);
    const fromQuery = params.get("token");
    if (fromQuery) {
      window.sessionStorage.setItem("clio-dashboard-token", fromQuery);
      return fromQuery;
    }
    return window.sessionStorage.getItem("clio-dashboard-token");
  } catch {
    return null;
  }
}

function readApiBase(): string {
  try {
    const params = new URLSearchParams(window.location.search);
    const fromQuery = params.get("api");
    if (fromQuery) {
      return fromQuery.replace(/\/+$/, "");
    }
  } catch {
    // Ignore URL errors.
  }
  return "";
}

function buildWindowParams(filters: TelemetryQueryFilters): URLSearchParams {
  const params = new URLSearchParams();
  const now = new Date();
  let start: Date;
  let end = now;

  if (filters.window === "custom" && filters.startIso && filters.endIso) {
    start = new Date(filters.startIso);
    end = new Date(filters.endIso);
  } else {
    const hours =
      filters.window === "24h"
        ? 24
        : filters.window === "7d"
          ? 24 * 7
          : filters.window === "30d"
            ? 24 * 30
            : 24 * 90;
    start = new Date(now.getTime() - hours * 3600 * 1000);
  }

  params.set("window", filters.window === "custom" ? "custom" : filters.window);
  params.set("start", start.toISOString());
  params.set("end", end.toISOString());

  if (filters.orgUnit) params.set("org_unit", filters.orgUnit);
  if (filters.providerId) params.set("provider_id", filters.providerId);
  if (filters.modelId) params.set("model_id", filters.modelId);
  if (filters.capabilityKind) params.set("capability_kind", filters.capabilityKind);
  if (filters.rolloutRing) params.set("rollout_ring", filters.rolloutRing);
  if (filters.errorCode) params.set("error_code", filters.errorCode);
  return params;
}

async function fetchJson<T>(path: string, params?: URLSearchParams): Promise<T> {
  const base = readApiBase();
  const qs = params && params.toString() ? `?${params.toString()}` : "";
  const url = `${base}${path}${qs}`;
  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  const token = readAuthToken();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  const response = await fetch(url, { headers });
  if (!response.ok) {
    let code = `http_${response.status}`;
    let message = response.statusText || `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as {
        error?: { code?: string; message?: string };
        detail?: string;
      };
      if (body?.error?.code) code = body.error.code;
      if (body?.error?.message) message = body.error.message;
      else if (typeof body?.detail === "string") message = body.detail;
    } catch {
      // Non-JSON error body.
    }
    throw new TelemetryApiError(response.status, code, message);
  }
  return (await response.json()) as T;
}

function unwrapArray<T>(payload: unknown, keys: string[]): T[] {
  if (Array.isArray(payload)) return payload as T[];
  if (payload && typeof payload === "object") {
    const obj = payload as Record<string, unknown>;
    for (const key of keys) {
      if (Array.isArray(obj[key])) {
        return obj[key] as T[];
      }
    }
  }
  return [];
}

function prefixFor(scope: TelemetryScope): string {
  return scope === "organization" ? "/v1/org/telemetry" : "/v1/telemetry";
}

export async function fetchSummary(
  scope: TelemetryScope,
  filters: TelemetryQueryFilters,
): Promise<TelemetrySummary> {
  return fetchJson<TelemetrySummary>(
    `${prefixFor(scope)}/summary`,
    buildWindowParams(filters),
  );
}

export async function fetchTimeseries(
  scope: TelemetryScope,
  filters: TelemetryQueryFilters,
): Promise<TelemetryTimeseriesPoint[]> {
  const data = await fetchJson<unknown>(
    `${prefixFor(scope)}/timeseries`,
    buildWindowParams(filters),
  );
  return unwrapArray<TelemetryTimeseriesPoint>(data, ["points", "items", "series", "rows"]);
}

export async function fetchModels(
  scope: TelemetryScope,
  filters: TelemetryQueryFilters,
): Promise<ModelUsageRow[]> {
  const data = await fetchJson<unknown>(
    `${prefixFor(scope)}/models`,
    buildWindowParams(filters),
  );
  return unwrapArray<ModelUsageRow>(data, ["models", "items", "rows"]);
}

export async function fetchCapabilities(
  scope: TelemetryScope,
  filters: TelemetryQueryFilters,
): Promise<CapabilityUsageRow[]> {
  const data = await fetchJson<unknown>(
    `${prefixFor(scope)}/capabilities`,
    buildWindowParams(filters),
  );
  return unwrapArray<CapabilityUsageRow>(data, ["capabilities", "items", "rows"]);
}

export async function fetchFailures(
  scope: TelemetryScope,
  filters: TelemetryQueryFilters,
): Promise<FailureHotspotRow[]> {
  const data = await fetchJson<unknown>(
    `${prefixFor(scope)}/failures`,
    buildWindowParams(filters),
  );
  return unwrapArray<FailureHotspotRow>(data, ["failures", "items", "rows"]);
}

export async function fetchLocalStatus(): Promise<TelemetryStorageStatus> {
  return fetchJson<TelemetryStorageStatus>("/v1/telemetry/status");
}

export async function fetchCohorts(
  filters: TelemetryQueryFilters,
): Promise<CohortUsageRow[]> {
  const data = await fetchJson<unknown>(
    "/v1/org/telemetry/cohorts",
    buildWindowParams(filters),
  );
  return unwrapArray<CohortUsageRow>(data, ["cohorts", "items", "rows"]);
}

export async function fetchClients(
  filters: TelemetryQueryFilters,
): Promise<FleetClientRow[]> {
  const data = await fetchJson<unknown>(
    "/v1/org/telemetry/clients",
    buildWindowParams(filters),
  );
  return unwrapArray<FleetClientRow>(data, ["clients", "items", "rows"]);
}

export async function fetchRollouts(
  filters: TelemetryQueryFilters,
): Promise<RolloutRingSummary[]> {
  const data = await fetchJson<unknown>(
    "/v1/org/telemetry/rollouts",
    buildWindowParams(filters),
  );
  return unwrapArray<RolloutRingSummary>(data, ["rollouts", "items", "rows"]);
}

export async function probeOrgScope(): Promise<boolean> {
  try {
    await fetchJson<TelemetrySummary>(
      "/v1/org/telemetry/summary",
      buildWindowParams({ window: "24h" }),
    );
    return true;
  } catch (err) {
    if (err instanceof TelemetryApiError && (err.status === 404 || err.status === 501)) {
      return false;
    }
    return false;
  }
}

