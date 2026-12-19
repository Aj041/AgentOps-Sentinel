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
import auditsFixture from "../fixtures/audits.json";
import incidentsFixture from "../fixtures/incidents.json";
import incidentTimelinesFixture from "../fixtures/incidentTimelines.json";
import investigationsFixture from "../fixtures/investigations.json";
import metricsFixture from "../fixtures/metrics.json";
import replaysFixture from "../fixtures/replays.json";
import telemetryFixture from "../fixtures/telemetry.json";
import verificationsFixture from "../fixtures/verifications.json";
import { getDashboardEnvConfig } from "./config";
import type {
  ActiveConfig,
  AppSummary,
  AuditEntry,
  DataSourceKind,
  EvidenceBundleResult,
  HealthStatus,
  Incident,
  IncidentState,
  IncidentTimelineEntry,
  InvestigationReport,
  MetricsSummary,
  ReplayReport,
  SelfMonitoringStatus,
  TelemetryEvent,
  UsageSummaryStatus,
  VerificationReport,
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

function normalizeBackendReplayReport(raw: Record<string, unknown>): ReplayReport {
  // Already flat (fixture shape)
  if (typeof raw["verdict"] === "string" && raw["baseline_metrics"]) {
    return raw as unknown as ReplayReport;
  }
  // Nested Phase 4A/6A backend response: { replay_id, incident_id, mode, input_ids, policy, report: {...} }
  const nested = (raw["report"] ?? {}) as Record<string, unknown>;
  const policy = (raw["policy"] ?? {}) as Record<string, unknown>;
  const passed = Boolean(nested["passed"]);
  const baseRaw = (nested["baseline_metrics"] ?? {}) as Record<string, unknown>;
  const candRaw = (nested["candidate_metrics"] ?? {}) as Record<string, unknown>;
  const gatesRaw = Array.isArray(nested["gates"])
    ? (nested["gates"] as Array<Record<string, unknown>>)
    : [];

  const toMetrics = (m: Record<string, unknown>) => ({
    p95_latency_ms: (m["p95_ms"] ?? m["p95_latency_ms"] ?? null) as number | null,
    cache_hit_rate: (m["cache_hit_rate"] ?? null) as number | null,
    tokens_per_task: (m["tokens_per_completed_task"] ?? m["tokens_per_task"] ?? null) as number | null,
    completion_rate: (m["completion_rate"] ?? null) as number | null,
    success_rate: (m["success_rate"] ?? null) as number | null,
  });

  const checks = gatesRaw.map((g) => ({
    name: String(g["name"] ?? "gate"),
    rule_description: String(g["explanation"] ?? ""),
    observed: (g["observed"] ?? null) as number | string | null,
    target: String(g["required"] ?? g["target"] ?? "policy v1"),
    passed: Boolean(g["passed"]),
    evaluable: g["evaluable"] !== false,
  }));

  const failedNames = checks.filter((c) => !c.passed).map((c) => c.name);
  const inputIds = Array.isArray(raw["input_ids"]) ? raw["input_ids"] : [];

  return {
    replay_id: String(raw["replay_id"] ?? ""),
    incident_id: String(raw["incident_id"] ?? ""),
    verdict: passed ? "PASSED" : "REJECTED",
    rejection_reason: passed
      ? null
      : String(raw["error"] ?? (failedNames.join(", ") || "policy_failed")),
    adapter_name: String(nested["adapter"] ?? "unknown"),
    adapter_version: String(nested["adapter_version"] ?? "1"),
    data_source: String(raw["mode"] ?? "mock").toUpperCase() === "REAL" ? "REAL" : "MOCK",
    case_count: Number(baseRaw["samples"] ?? inputIds.length),
    min_required_cases: Number(policy["min_samples"] ?? 50),
    seed: null,
    baseline_metrics: toMetrics(baseRaw),
    candidate_metrics: toMetrics(candRaw),
    checks,
  };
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
  const raw = await fetchJson<Record<string, unknown>>(
    `/api/v1/apps/${encodeURIComponent(appId)}/replays/${encodeURIComponent(replayId)}/report`
  );
  return normalizeBackendReplayReport(raw);
}

export async function getMetrics(appId: string): Promise<MetricsSummary> {
  if (isFixtureMode()) {
    return structuredClone(metricsFixture) as MetricsSummary;
  }
  return fetchJson<MetricsSummary>(
    `/api/v1/apps/${encodeURIComponent(appId)}/metrics`
  );
}

export interface ApprovalPayload {
  decision: "approve" | "reject";
  actor: string;
  comment: string;
  proposal_id: string;
  replay_report_id: string;
  expected_active_version: number;
}

export interface ApiActionResult {
  status: number;
  body: Record<string, unknown>;
}

/** Step 1: Submit human approval or rejection via the server-side proxy (no blind retries). */
export async function submitIncidentApproval(
  appId: string,
  incidentId: string,
  payload: ApprovalPayload
): Promise<ApiActionResult> {
  if (isFixtureMode()) {
    return {
      status: 200,
      body: { status: payload.decision === "approve" ? "approved_pending_apply" : "rejected" },
    };
  }
  const { apiBaseUrl } = getDashboardEnvConfig();
  const resp = await fetch(
    `${apiBaseUrl}/proxy/apps/${encodeURIComponent(appId)}/incidents/${encodeURIComponent(incidentId)}/approval`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-CSRF-Token": "dashboard-ui",
      },
      body: JSON.stringify(payload),
    }
  );
  const parsed = (await resp.json().catch(() => ({}))) as Record<string, unknown>;
  return { status: resp.status, body: parsed };
}

export async function getVerificationReportForIncident(
  appId: string,
  incidentId: string,
  remediationId?: string
): Promise<VerificationReport | null> {
  if (isFixtureMode()) {
    const all = Object.values(
      verificationsFixture as Record<string, VerificationReport>
    );
    const match = all.find((v) => v.incident_id === incidentId);
    return match ? (structuredClone(match) as VerificationReport) : null;
  }
  if (!remediationId) {
    return null;
  }
  return fetchJson<VerificationReport>(
    `/api/v1/apps/${encodeURIComponent(appId)}/remediations/${encodeURIComponent(remediationId)}/report`
  );
}

export async function getAuditHistoryForIncident(
  appId: string,
  incidentId: string
): Promise<AuditEntry[]> {
  if (isFixtureMode()) {
    return structuredClone(auditsFixture) as AuditEntry[];
  }
  const entries = await getIncidentTimeline(appId, incidentId);
  return entries.map((e) => ({
    id: String(e.id),
    kind: "transition",
    actor: String(e.details["actor"] ?? "system"),
    timestamp: e.timestamp,
    reason: String(e.details["reason"] ?? e.event_type),
    details: e.details,
  }));
}

export async function triggerManualRollback(
  appId: string,
  incidentId: string
): Promise<ApiActionResult> {
  if (isFixtureMode()) {
    return { status: 202, body: { status: "rollback_requested" } };
  }
  const { apiBaseUrl } = getDashboardEnvConfig();
  const resp = await fetch(
    `${apiBaseUrl}/proxy/apps/${encodeURIComponent(appId)}/incidents/${encodeURIComponent(incidentId)}/rollback`,
    {
      method: "POST",
      headers: {
        Accept: "application/json",
        "X-CSRF-Token": "dashboard-ui",
      },
    }
  );
  const parsed = (await resp.json().catch(() => ({}))) as Record<string, unknown>;
  return { status: resp.status, body: parsed };
}

export async function applyApprovedIncident(
  appId: string,
  incidentId: string
): Promise<ApiActionResult> {
  if (isFixtureMode()) {
    return { status: 201, body: { applied_version: 2, status: "APPLIED" } };
  }
  const { apiBaseUrl } = getDashboardEnvConfig();
  const resp = await fetch(
    `${apiBaseUrl}/proxy/apps/${encodeURIComponent(appId)}/incidents/${encodeURIComponent(incidentId)}/apply`,
    {
      method: "POST",
      headers: {
        Accept: "application/json",
        "X-CSRF-Token": "dashboard-ui",
      },
    }
  );
  const parsed = (await resp.json().catch(() => ({}))) as Record<string, unknown>;
  return { status: resp.status, body: parsed };
}

export async function fetchSelfMonitoring(): Promise<SelfMonitoringStatus> {
  const now = new Date().toISOString();
  if (isFixtureMode()) {
    return {
      available: false,
      status: "not available yet",
      captured_at: now,
      data: null,
    };
  }
  try {
    const raw = await fetchJson<Record<string, unknown>>("/proxy/diagnostics/self");
    const available = Boolean(raw.available);
    const rawData =
      raw.data && typeof raw.data === "object"
        ? (raw.data as Record<string, unknown>)
        : null;
    return {
      available,
      status: String(raw.status ?? (available ? "ok" : "not available yet")),
      captured_at: String(raw.captured_at ?? now),
      data: rawData
        ? {
            detector_loop_last_run:
              typeof rawData.detector_loop_last_run === "string"
                ? rawData.detector_loop_last_run
                : null,
            investigation_failures:
              typeof rawData.investigation_failures === "number"
                ? rawData.investigation_failures
                : null,
            llm_budget_exhausted_count:
              typeof rawData.llm_budget_exhausted_count === "number"
                ? rawData.llm_budget_exhausted_count
                : null,
            stage_timings_ms:
              rawData.stage_timings_ms &&
              typeof rawData.stage_timings_ms === "object"
                ? (rawData.stage_timings_ms as Record<string, number | null>)
                : null,
          }
        : null,
    };
  } catch {
    return {
      available: false,
      status: "not available yet",
      captured_at: now,
      data: null,
    };
  }
}

export async function fetchUsageSummary(): Promise<UsageSummaryStatus> {
  const now = new Date().toISOString();
  if (isFixtureMode()) {
    return {
      available: false,
      status: "not available yet",
      captured_at: now,
      by_data_source: [],
    };
  }
  try {
    const raw = await fetchJson<Record<string, unknown>>("/proxy/diagnostics/usage");
    const available = Boolean(raw.available);
    const dataObj =
      raw.data && typeof raw.data === "object"
        ? (raw.data as Record<string, unknown>)
        : null;
    const rawRows = Array.isArray(dataObj?.by_data_source)
      ? (dataObj.by_data_source as Array<Record<string, unknown>>)
      : [];
    const by_data_source = rawRows.map((row) => ({
      data_source: String(row.data_source ?? "unknown"),
      llm_calls: typeof row.llm_calls === "number" ? row.llm_calls : null,
      tokens_in: typeof row.tokens_in === "number" ? row.tokens_in : null,
      tokens_out: typeof row.tokens_out === "number" ? row.tokens_out : null,
      // Never coerce null/unknown cost to 0.
      estimated_cost:
        typeof row.estimated_cost === "number" ? row.estimated_cost : null,
    }));
    return {
      available,
      status: String(raw.status ?? (available ? "ok" : "not available yet")),
      captured_at: String(raw.captured_at ?? now),
      by_data_source,
    };
  } catch {
    return {
      available: false,
      status: "not available yet",
      captured_at: now,
      by_data_source: [],
    };
  }
}

export async function downloadRedactedEvidenceBundle(): Promise<EvidenceBundleResult> {
  const now = new Date().toISOString();
  if (isFixtureMode()) {
    return {
      status: 200,
      capturedAt: now,
      filename: "sentinel-evidence-fixture.json",
      payload: {
        captured_at: now,
        redacted: true,
        data_source: "FIXTURE",
        note: "Fixture evidence bundle — not live production data.",
      },
      error: null,
    };
  }
  const { apiBaseUrl } = getDashboardEnvConfig();
  const resp = await fetch(`${apiBaseUrl}/proxy/diagnostics/evidence-bundle`, {
    method: "POST",
    headers: {
      Accept: "application/json",
      "X-CSRF-Token": "dashboard-ui",
    },
  });
  if (!resp.ok) {
    const errBody = (await resp.json().catch(() => ({}))) as Record<string, unknown>;
    return {
      status: resp.status,
      capturedAt: null,
      filename: null,
      payload: null,
      error:
        resp.status === 401
          ? "Admin/operator authentication required by proxy to download evidence bundle."
          : String(errBody.detail ?? `HTTP ${resp.status}`),
    };
  }
  const parsed = (await resp.json()) as Record<string, unknown>;
  const capturedAt =
    typeof parsed.captured_at === "string" ? parsed.captured_at : now;
  const disp = resp.headers.get("content-disposition") ?? "";
  const match = /filename="([^"]+)"/.exec(disp);
  return {
    status: resp.status,
    capturedAt,
    filename: match?.[1] ?? `sentinel-evidence-${capturedAt.replace(/[:.]/g, "-")}.json`,
    payload: parsed,
    error: null,
  };
}
