/**
 * Typed dashboard API client.
 *
 * Reads contract-shaped fixtures when VITE_USE_FIXTURES=true and calls the
 * configured API base URL (expected to be a server-side proxy in live mode)
 * otherwise. Never attaches browser-stored credentials and never calls admin
 * registration routes.
 */

import activeConfigFixture from "../fixtures/activeConfig.json";
import appsFixture from "../fixtures/apps.json";
import incidentsFixture from "../fixtures/incidents.json";
import metricsFixture from "../fixtures/metrics.json";
import telemetryFixture from "../fixtures/telemetry.json";
import { getDashboardEnvConfig } from "./config";
import type {
  ActiveConfig,
  AppSummary,
  DataSourceKind,
  HealthStatus,
  Incident,
  MetricsSummary,
  TelemetryEvent,
} from "./types";

async function fetchJson<T>(path: string): Promise<T> {
  const { apiBaseUrl } = getDashboardEnvConfig();
  const response = await fetch(`${apiBaseUrl}${path}`, {
    method: "GET",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    throw new Error(`Request failed with HTTP ${response.status}`);
  }
  return (await response.json()) as T;
}

export function isFixtureMode(): boolean {
  return getDashboardEnvConfig().useFixtures;
}

export function deriveDataSource(
  events: TelemetryEvent[],
  activeConfig: ActiveConfig | null
): DataSourceKind {
  if (isFixtureMode()) {
    return "FIXTURE";
  }
  const hasRealEvent = events.some((ev) => ev.provider !== "mock");
  if (hasRealEvent) {
    return "REAL";
  }
  if (activeConfig && activeConfig.provider.primary !== "mock") {
    return "REAL";
  }
  return "MOCK";
}

export async function getHealth(): Promise<HealthStatus> {
  if (isFixtureMode()) {
    return { status: "ok" };
  }
  return fetchJson<HealthStatus>("/api/v1/health");
}

export async function getApps(): Promise<AppSummary[]> {
  if (isFixtureMode()) {
    return structuredClone(appsFixture) as AppSummary[];
  }
  // In live mode, the server-side proxy supplies the configured application list.
  return fetchJson<AppSummary[]>("/proxy/apps");
}

export async function getActiveConfig(appId: string): Promise<ActiveConfig> {
  if (isFixtureMode()) {
    return structuredClone(activeConfigFixture) as ActiveConfig;
  }
  return fetchJson<ActiveConfig>(`/api/v1/apps/${encodeURIComponent(appId)}/config`);
}

export async function getTelemetry(appId: string): Promise<TelemetryEvent[]> {
  if (isFixtureMode()) {
    return structuredClone(telemetryFixture) as TelemetryEvent[];
  }
  return fetchJson<TelemetryEvent[]>(
    `/api/v1/apps/${encodeURIComponent(appId)}/telemetry`
  );
}

export async function getIncidents(appId: string): Promise<Incident[]> {
  if (isFixtureMode()) {
    return structuredClone(incidentsFixture) as Incident[];
  }
  return fetchJson<Incident[]>(`/api/v1/apps/${encodeURIComponent(appId)}/incidents`);
}

export async function getMetrics(appId: string): Promise<MetricsSummary> {
  if (isFixtureMode()) {
    return structuredClone(metricsFixture) as MetricsSummary;
  }
  return fetchJson<MetricsSummary>(
    `/api/v1/apps/${encodeURIComponent(appId)}/metrics`
  );
}
