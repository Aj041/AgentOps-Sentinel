import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { ActiveConfig, Incident, MetricsSummary, TelemetryEvent } from "../api/types";
import { FixtureBanner } from "../components/FixtureBanner";

export interface OverviewPageProps {
  loading: boolean;
  error: string | null;
  useFixtures: boolean;
  healthStatus: string | null;
  activeConfig: ActiveConfig | null;
  telemetry: TelemetryEvent[];
  incidents: Incident[];
  metrics: MetricsSummary | null;
}

/** Phase 1B Overview page: one latency chart with text summary and one status card. */
export function OverviewPage({
  loading,
  error,
  useFixtures,
  healthStatus,
  activeConfig,
  telemetry,
  incidents,
  metrics,
}: OverviewPageProps) {
  if (loading) {
    return <p className="text-sm text-slate-600">Loading overview data...</p>;
  }
  if (error) {
    return (
      <div role="alert" className="rounded-md border border-red-300 bg-red-50 p-4 text-sm text-red-900">
        Failed to load overview: {error}
      </div>
    );
  }

  const chartData = telemetry.map((ev, index) => ({
    label: ev.timestamp.slice(11, 19) || `#${index + 1}`,
    latency_ms: ev.latency_ms,
  }));

  const latencies = telemetry.map((ev) => ev.latency_ms);
  const minLatency = latencies.length > 0 ? Math.min(...latencies) : 0;
  const maxLatency = latencies.length > 0 ? Math.max(...latencies) : 0;
  const avgLatency =
    latencies.length > 0
      ? Math.round(latencies.reduce((sum, n) => sum + n, 0) / latencies.length)
      : 0;

  return (
    <section aria-labelledby="overview-heading">
      <FixtureBanner visible={useFixtures} />
      <h2 id="overview-heading" className="text-xl font-semibold text-slate-900">
        Overview
      </h2>

      <div className="mt-4 grid gap-6 lg:grid-cols-3">
        <div className="rounded-lg border border-slate-200 bg-white p-5 shadow-xs lg:col-span-2">
          <h3 className="text-base font-semibold text-slate-900">
            Request Latency (ms)
          </h3>
          {chartData.length === 0 ? (
            <p className="mt-4 text-sm text-slate-600">
              No telemetry events available yet.
            </p>
          ) : (
            <>
              <div className="mt-4 h-64 w-full" aria-label="Request latency line chart">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={chartData}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                    <XAxis dataKey="label" stroke="#475569" fontSize={12} />
                    <YAxis stroke="#475569" fontSize={12} unit="ms" />
                    <Tooltip />
                    <Line
                      type="monotone"
                      dataKey="latency_ms"
                      stroke="#4338ca"
                      strokeWidth={2}
                      dot={{ r: 4 }}
                      isAnimationActive={false}
                    />
                  </LineChart>
                </ResponsiveContainer>
              </div>
              <p className="mt-3 text-xs text-slate-700" data-testid="latency-chart-summary">
                Chart summary: {chartData.length} events shown; latency ranges from{" "}
                {minLatency} ms to {maxLatency} ms (average {avgLatency} ms).
              </p>
            </>
          )}
        </div>

        <div className="rounded-lg border border-slate-200 bg-white p-5 shadow-xs">
          <h3 className="text-base font-semibold text-slate-900">Service Status</h3>
          <dl className="mt-4 space-y-3 text-sm">
            <div className="flex justify-between border-b border-slate-100 pb-2">
              <dt className="text-slate-600">Health</dt>
              <dd className="font-medium text-slate-900">{healthStatus ?? "unknown"}</dd>
            </div>
            <div className="flex justify-between border-b border-slate-100 pb-2">
              <dt className="text-slate-600">Active Config Version</dt>
              <dd className="font-medium text-slate-900">
                {activeConfig ? `v${activeConfig.version}` : "none"}
              </dd>
            </div>
            <div className="flex justify-between border-b border-slate-100 pb-2">
              <dt className="text-slate-600">Observed Requests</dt>
              <dd className="font-medium text-slate-900">
                {metrics ? metrics.request_count : telemetry.length}
              </dd>
            </div>
            <div className="flex justify-between border-b border-slate-100 pb-2">
              <dt className="text-slate-600">Open Incidents</dt>
              <dd className="font-medium text-slate-900">{incidents.length}</dd>
            </div>
            <div className="flex justify-between">
              <dt className="text-slate-600">Aggregate Cost</dt>
              <dd className="font-medium text-slate-900">
                {metrics?.estimated_aggregate_cost != null
                  ? `$${metrics.estimated_aggregate_cost.toFixed(5)}`
                  : "Unknown"}
              </dd>
            </div>
          </dl>
        </div>
      </div>
    </section>
  );
}
