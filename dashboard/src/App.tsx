import { useCallback, useEffect, useState } from "react";
import {
  deriveDataSource,
  fetchSelfMonitoring,
  fetchUsageSummary,
  getActiveConfig,
  getApps,
  getAuditHistoryForIncident,
  getHealth,
  getIncidentTimeline,
  getIncidents,
  getInvestigationReportForIncident,
  getMetrics,
  getReady,
  getReplayReportForIncident,
  getTelemetry,
  getVerificationReportForIncident,
  isFixtureMode,
} from "./api/client";
import { getDashboardEnvConfig } from "./api/config";
import type {
  ActiveConfig,
  AppSummary,
  AuditEntry,
  Incident,
  IncidentTimelineEntry,
  InvestigationReport,
  MetricsSummary,
  ReplayReport,
  SelfMonitoringStatus,
  TelemetryEvent,
  UsageSummaryStatus,
  VerificationReport,
} from "./api/types";
import { DataSourceBadge } from "./components/DataSourceBadge";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ConfigPage } from "./pages/ConfigPage";
import { DiagnosticsPage } from "./pages/DiagnosticsPage";
import { IncidentDetailPage } from "./pages/IncidentDetailPage";
import { IncidentsPage } from "./pages/IncidentsPage";
import { OverviewPage } from "./pages/OverviewPage";
import { PlaceholderPage } from "./pages/PlaceholderPage";

type NavSection = "overview" | "incidents" | "config" | "benchmarks" | "diagnostics";

const NAV_ITEMS: ReadonlyArray<{ id: NavSection; label: string }> = [
  { id: "overview", label: "Overview" },
  { id: "incidents", label: "Incidents" },
  { id: "config", label: "Config" },
  { id: "benchmarks", label: "Benchmarks" },
  { id: "diagnostics", label: "Diagnostics" },
];

/** AgentOps Sentinel dashboard shell with live proxy polling and fixture mode. */
export function App() {
  const envCfg = getDashboardEnvConfig();
  const [section, setSection] = useState<NavSection>("overview");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [paused, setPaused] = useState(false);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<string | null>(null);
  const [apps, setApps] = useState<AppSummary[]>([]);
  const [healthStatus, setHealthStatus] = useState<string | null>(null);
  const [readyStatus, setReadyStatus] = useState<string | null>(null);
  const [activeConfig, setActiveConfig] = useState<ActiveConfig | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryEvent[]>([]);
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [metrics, setMetrics] = useState<MetricsSummary | null>(null);
  const [selfMonitoring, setSelfMonitoring] = useState<SelfMonitoringStatus | null>(null);
  const [usageSummary, setUsageSummary] = useState<UsageSummaryStatus | null>(null);

  const [selectedIncident, setSelectedIncident] = useState<Incident | null>(null);
  const [timeline, setTimeline] = useState<IncidentTimelineEntry[]>([]);
  const [investigationReport, setInvestigationReport] =
    useState<InvestigationReport | null>(null);
  const [replayReport, setReplayReport] = useState<ReplayReport | null>(null);
  const [verificationReport, setVerificationReport] =
    useState<VerificationReport | null>(null);
  const [auditEntries, setAuditEntries] = useState<AuditEntry[]>([]);
  const [loadingTimeline, setLoadingTimeline] = useState(false);
  const [timelineError, setTimelineError] = useState<string | null>(null);

  const useFixtures = isFixtureMode();

  const loadData = useCallback(async () => {
    try {
      const [health, ready, appList, selfStatus, usageStatus] = await Promise.all([
        getHealth(),
        getReady().catch(() => ({ status: "unavailable" })),
        getApps(),
        fetchSelfMonitoring(),
        fetchUsageSummary(),
      ]);
      setHealthStatus(health.status);
      setReadyStatus(ready.status);
      setApps(appList);
      setSelfMonitoring(selfStatus);
      setUsageSummary(usageStatus);

      const primaryApp = appList[0];
      if (!primaryApp) {
        setError(null);
        setLastUpdatedAt(new Date().toISOString().slice(11, 19) + "Z");
        setLoading(false);
        return;
      }

      const [cfg, events, incidentList, metricSummary] = await Promise.all([
        getActiveConfig(primaryApp.app_id),
        getTelemetry(primaryApp.app_id),
        getIncidents(primaryApp.app_id),
        getMetrics(primaryApp.app_id),
      ]);
      setActiveConfig(cfg);
      setTelemetry(events);
      setIncidents(incidentList);
      setMetrics(metricSummary);
      setError(null);
      setLastUpdatedAt(new Date().toISOString().slice(11, 19) + "Z");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unknown error");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    if (paused || useFixtures) {
      return;
    }
    const id = window.setInterval(() => {
      void loadData();
    }, envCfg.refreshSeconds * 1000);
    return () => window.clearInterval(id);
  }, [paused, useFixtures, envCfg.refreshSeconds, loadData]);

  const handleSelectIncident = useCallback(
    async (incident: Incident) => {
      setSelectedIncident(incident);
      setLoadingTimeline(true);
      setTimelineError(null);
      setInvestigationReport(null);
      try {
        const entries = await getIncidentTimeline(
          incident.app_id,
          incident.incident_id
        );
        setTimeline(entries);
        const invEntry = entries.find(
          (e) => typeof e.details["investigation_id"] === "string"
        );
        const invId = invEntry
          ? String(invEntry.details["investigation_id"])
          : undefined;
        const repEntry = entries.find(
          (e) => typeof e.details["replay_id"] === "string"
        );
        const repId = repEntry ? String(repEntry.details["replay_id"]) : undefined;
        const remEntry = entries.find(
          (e) => typeof e.details["remediation_id"] === "string"
        );
        const remId = remEntry
          ? String(remEntry.details["remediation_id"])
          : undefined;
        const [report, replay, verification, audits] = await Promise.all([
          getInvestigationReportForIncident(
            incident.app_id,
            incident.incident_id,
            invId
          ),
          getReplayReportForIncident(
            incident.app_id,
            incident.incident_id,
            repId
          ),
          getVerificationReportForIncident(
            incident.app_id,
            incident.incident_id,
            remId
          ),
          getAuditHistoryForIncident(incident.app_id, incident.incident_id),
        ]);
        setInvestigationReport(report);
        setReplayReport(replay);
        setVerificationReport(verification);
        setAuditEntries(audits);
      } catch (err) {
        setTimeline([]);
        setTimelineError(err instanceof Error ? err.message : "Unknown error");
      } finally {
        setLoadingTimeline(false);
      }
    },
    []
  );

  const dataSource = deriveDataSource(telemetry, activeConfig);
  const activeAppName = apps[0]?.name ?? "demo-app";

  return (
    <ErrorBoundary>
      <div className="flex min-h-screen flex-col bg-slate-50 text-slate-900">
        <header className="flex items-center justify-between border-b border-slate-200 bg-white px-6 py-3.5">
          <div className="flex items-center gap-3">
            <h1 className="text-lg font-bold tracking-tight text-slate-900">
              AgentOps Sentinel
            </h1>
            <span className="rounded bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-700">
              {activeAppName}
            </span>
          </div>
          <DataSourceBadge source={dataSource} />
        </header>

        <div className="flex flex-1 flex-col md:flex-row">
          <nav
            aria-label="Primary navigation"
            className="w-full border-b border-slate-200 bg-white p-4 md:w-56 md:border-r md:border-b-0"
          >
            <ul className="flex flex-row gap-1 overflow-x-auto md:flex-col">
              {NAV_ITEMS.map((item) => {
                const isActive = section === item.id;
                return (
                  <li key={item.id}>
                    <button
                      type="button"
                      onClick={() => {
                        setSection(item.id);
                        if (item.id !== "incidents") {
                          setSelectedIncident(null);
                        }
                      }}
                      aria-current={isActive ? "page" : undefined}
                      className={`w-full rounded-md px-3 py-2 text-left text-sm font-medium transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${
                        isActive
                          ? "bg-indigo-600 text-white"
                          : "text-slate-700 hover:bg-slate-100 hover:text-slate-900"
                      }`}
                    >
                      {item.label}
                    </button>
                  </li>
                );
              })}
            </ul>
          </nav>

          <main className="flex-1 p-6">
            {section === "overview" && (
              <OverviewPage
                loading={loading}
                error={error}
                useFixtures={useFixtures}
                dataSource={dataSource}
                healthStatus={healthStatus}
                activeConfig={activeConfig}
                telemetry={telemetry}
                incidents={incidents}
                metrics={metrics}
                windowMinutes={envCfg.defaultWindowMinutes}
                refreshSeconds={envCfg.refreshSeconds}
                paused={paused}
                lastUpdatedAt={lastUpdatedAt}
                onTogglePause={() => setPaused((p) => !p)}
                onManualRefresh={() => {
                  void loadData();
                }}
              />
            )}
            {section === "incidents" &&
              (selectedIncident ? (
                <IncidentDetailPage
                  incident={selectedIncident}
                  timeline={timeline}
                  loadingTimeline={loadingTimeline}
                  investigationReport={investigationReport}
                  replayReport={replayReport}
                  verificationReport={verificationReport}
                  auditEntries={auditEntries}
                  activeConfig={activeConfig}
                  error={timelineError}
                  useFixtures={useFixtures}
                  dataSource={dataSource}
                  onBack={() => setSelectedIncident(null)}
                />
              ) : (
                <IncidentsPage
                  loading={loading}
                  error={error}
                  useFixtures={useFixtures}
                  dataSource={dataSource}
                  incidents={incidents}
                  refreshSeconds={envCfg.refreshSeconds}
                  paused={paused}
                  lastUpdatedAt={lastUpdatedAt}
                  onTogglePause={() => setPaused((p) => !p)}
                  onManualRefresh={() => {
                    void loadData();
                  }}
                  onSelectIncident={(inc) => {
                    void handleSelectIncident(inc);
                  }}
                />
              ))}
            {section === "config" && (
              <ConfigPage
                loading={loading}
                error={error}
                useFixtures={useFixtures}
                activeConfig={activeConfig}
              />
            )}
            {section === "benchmarks" && (
              <PlaceholderPage
                title="Benchmarks"
                description="Replay comparison charts and controlled mock vs. real benchmark tables will be added in Phase 4B."
                useFixtures={useFixtures}
                loading={loading}
                error={error}
              />
            )}
            {section === "diagnostics" && (
              <DiagnosticsPage
                useFixtures={useFixtures}
                dataSource={dataSource}
                healthStatus={healthStatus}
                readyStatus={readyStatus}
                activeConfig={activeConfig}
                selfMonitoring={selfMonitoring}
                usageSummary={usageSummary}
                lastUpdatedAt={lastUpdatedAt}
                error={error}
              />
            )}
          </main>
        </div>
      </div>
    </ErrorBoundary>
  );
}

export default App;
