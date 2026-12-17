import { useCallback, useEffect, useState } from "react";
import {
  deriveDataSource,
  getActiveConfig,
  getApps,
  getHealth,
  getIncidents,
  getMetrics,
  getTelemetry,
  isFixtureMode,
} from "./api/client";
import { getDashboardEnvConfig } from "./api/config";
import type {
  ActiveConfig,
  AppSummary,
  Incident,
  MetricsSummary,
  TelemetryEvent,
} from "./api/types";
import { DataSourceBadge } from "./components/DataSourceBadge";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ConfigPage } from "./pages/ConfigPage";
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
  const [activeConfig, setActiveConfig] = useState<ActiveConfig | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryEvent[]>([]);
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [metrics, setMetrics] = useState<MetricsSummary | null>(null);

  const useFixtures = isFixtureMode();

  const loadData = useCallback(async () => {
    try {
      const [health, appList] = await Promise.all([getHealth(), getApps()]);
      setHealthStatus(health.status);
      setApps(appList);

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
                      onClick={() => setSection(item.id)}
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
            {section === "config" && (
              <ConfigPage
                loading={loading}
                error={error}
                useFixtures={useFixtures}
                activeConfig={activeConfig}
              />
            )}
            {section === "incidents" && (
              <PlaceholderPage
                title="Incidents"
                description="Incident list, investigation timeline, and proposal inspection will be connected in Phases 2B-3B."
                useFixtures={useFixtures}
                loading={loading}
                error={error}
                itemCount={incidents.length}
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
              <PlaceholderPage
                title="Diagnostics"
                description="Client config health, telemetry delivery stats, and deployment readiness diagnostics will appear here in Phase 2B."
                useFixtures={useFixtures}
                loading={loading}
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
