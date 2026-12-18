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
import incidentTimelinesFixture from "../fixtures/incidentTimelines.json";
import investigationsFixture from "../fixtures/investigations.json";
import metricsFixture from "../fixtures/metrics.json";
import replaysFixture from "../fixtures/replays.json";
import telemetryFixture from "../fixtures/telemetry.json";
import { getDashboardEnvConfig } from "./config";
import type {
  ActiveConfig,
  AppSummary,
  DataSourceKind,
  HealthStatus,
  Incident,
  IncidentState,
  IncidentTimelineEntry,
  InvestigationReport,
  MetricsSummary,
  ReplayReport,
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

export async function getReady(): Promise<HealthStatus> {
  if (isFixtureMode()) {
    return { status: "ready" };
  }
  return fetchJson<HealthStatus>("/api/v1/ready");
}

export async function getInvestigationReportForIncident(
  appId: string,
  incidentId: string,
  investigationId?: string
): Promise<InvestigationReport | null> {
  if (isFixtureMode()) {
    const map = investigationsFixture as Record<string, InvestigationReport>;
    const found = map[incidentId];
    return found ? (structuredClone(found) as InvestigationReport) : null;
  }
  if (!investigationId) {
    return null;
  }
  return fetchJson<InvestigationReport>(
    `/api/v1/apps/${encodeURIComponent(appId)}/investigations/${encodeURIComponent(investigationId)}/report`
  );
}

export async function getApps(): Promise<AppSummary[]> {
  if (isFixtureMode()) {
    return structuredClone(appsFixture) as AppSummary[];
  }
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
    `/api/v1/apps/${encodeURIComponent(appId)}/telemetry?limit=200`
  );
}

export async function getIncidents(
  appId: string,
  stateFilter?: IncidentState | ""
): Promise<Incident[]> {
  if (isFixtureMode()) {
    const all = structuredClone(incidentsFixture) as Incident[];
    return stateFilter ? all.filter((inc) => inc.state === stateFilter) : all;
  }
  const params = new URLSearchParams({ limit: "100" });
  if (stateFilter) {
    params.set("state", stateFilter);
  }
  return fetchJson<Incident[]>(
    `/api/v1/apps/${encodeURIComponent(appId)}/incidents?${params.toString()}`
  );
}

export async function getIncidentById(
  appId: string,
  incidentId: string
): Promise<Incident> {
  if (isFixtureMode()) {
    const all = structuredClone(incidentsFixture) as Incident[];
    const match = all.find((inc) => inc.incident_id === incidentId);
    if (!match) {
      throw new Error("Incident not found in fixtures");
    }
    return match;
  }
  return fetchJson<Incident>(
    `/api/v1/apps/${encodeURIComponent(appId)}/incidents/${encodeURIComponent(incidentId)}`
  );
}

export async function getIncidentTimeline(
  appId: string,
  incidentId: string
): Promise<IncidentTimelineEntry[]> {
  if (isFixtureMode()) {
    const map = incidentTimelinesFixture as Record<string, IncidentTimelineEntry[]>;
    return structuredClone(map[incidentId] ?? []);
  }
  return fetchJson<IncidentTimelineEntry[]>(
    `/api/v1/apps/${encodeURIComponent(appId)}/incidents/${encodeURIComponent(incidentId)}/timeline?limit=100`
  );
}

export async function getReplayReportForIncident(
  appId: string,
  incidentId: string,
  replayId?: string
): Promise<ReplayReport | null> {
  if (isFixtureMode()) {
    const all = Object.values(
      replaysFixture as Record<string, ReplayReport>
    );
    const match = all.find((r) => r.incident_id === incidentId);
    return match ? (structuredClone(match) as ReplayReport) : null;
  }
  if (!replayId) {
    return null;
  }
  return fetchJson<ReplayReport>(
    `/api/v1/apps/${encodeURIComponent(appId)}/replays/${encodeURIComponent(replayId)}/report`
  );
}

export async function getMetrics(appId: string): Promise<MetricsSummary> {
  if (isFixtureMode()) {
    return structuredClone(metricsFixture) as MetricsSummary;
  }
  return fetchJson<MetricsSummary>(
    `/api/v1/apps/${encodeURIComponent(appId)}/metrics`
  );
}
