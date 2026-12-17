import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type {
  ActiveConfig,
  DataSourceKind,
  Incident,
  MetricsSummary,
  TelemetryEvent,
} from "../api/types";
import { DataSourceBadge } from "../components/DataSourceBadge";
import { FixtureBanner } from "../components/FixtureBanner";
import {
  MIN_CHART_SAMPLES,
  aggregateTelemetryForDashboard,
  type ConfigVersionMarker,
} from "../utils/telemetryMetrics";

export interface OverviewPageProps {
  loading: boolean;
  error: string | null;
  useFixtures: boolean;
  dataSource: DataSourceKind;
  healthStatus: string | null;
  activeConfig: ActiveConfig | null;
  telemetry: TelemetryEvent[];
  incidents: Incident[];
  metrics: MetricsSummary | null;
  windowMinutes: number;
  refreshSeconds: number;
  paused: boolean;
  lastUpdatedAt: string | null;
  onTogglePause: () => void;
  onManualRefresh: () => void;
}

interface MetricPanelProps {
  testId: string;
  title: string;
  aggregationNote: string;
  dataSource: DataSourceKind;
  windowMinutes: number;
  sampleCount: number;
  hasEnoughData: boolean;
  summaryText: string;
  children: React.ReactNode;
}

function MetricPanel({
  testId,
  title,
  aggregationNote,
  dataSource,
  windowMinutes,
  sampleCount,
  hasEnoughData,
  summaryText,
  children,
}: MetricPanelProps) {
  return (
    <article
      data-testid={testId}
      className="rounded-lg border border-slate-200 bg-white p-4 shadow-xs"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-slate-900">{title}</h3>
          <p
            className="text-xs text-slate-600"
            title={aggregationNote}
          >
            Dashboard-computed · Window: {windowMinutes}m · Samples: {sampleCount}
          </p>
        </div>
        <DataSourceBadge source={dataSource} />
      </div>

      {!hasEnoughData ? (
        <div
          data-testid={`${testId}-empty`}
          className="mt-4 flex h-44 items-center justify-center rounded border border-dashed border-slate-200 bg-slate-50 px-4 text-center text-sm text-slate-600"
        >
          Not enough data (need at least {MIN_CHART_SAMPLES} events; currently{" "}
          {sampleCount}).
        </div>
      ) : (
        <div className="mt-3 h-48 w-full" aria-label={`${title} chart`}>
          {children}
        </div>
      )}

      <p
        className="mt-2.5 text-xs text-slate-700"
        data-testid={`${testId}-summary`}
      >
        {summaryText}
      </p>
    </article>
  );
}

function renderVersionMarkers(markers: ConfigVersionMarker[]) {
  return markers.map((m) => (
    <ReferenceLine
      key={`${m.bucket}-v${m.version}`}
      x={m.bucket}
      stroke="#64748b"
      strokeDasharray="3 3"
      label={{ value: `v${m.version}`, position: "top", fontSize: 10, fill: "#475569" }}
    />
  ));
}

/** Overview page: live or fixture-backed Recharts metrics panels and service status card. */
export function OverviewPage({
  loading,
  error,
  useFixtures,
  dataSource,
  healthStatus,
  activeConfig,
  telemetry,
  incidents,
  metrics,
  windowMinutes,
  refreshSeconds,
  paused,
  lastUpdatedAt,
  onTogglePause,
  onManualRefresh,
}: OverviewPageProps) {
  if (loading && telemetry.length === 0) {
    return (
      <p data-testid="overview-loading" className="text-sm text-slate-600">
        Loading overview metrics...
      </p>
    );
  }

  const agg = aggregateTelemetryForDashboard(telemetry);
  const tokensText =
    agg.overallTokensPerTask === null
      ? "unknown"
      : `${agg.overallTokensPerTask}`;
  const costText =
    metrics?.estimated_aggregate_cost != null
      ? `$${metrics.estimated_aggregate_cost.toFixed(5)}`
      : "unknown";

  return (
    <section aria-labelledby="overview-heading">
      <FixtureBanner visible={useFixtures} />

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 id="overview-heading" className="text-xl font-semibold text-slate-900">
            Overview
          </h2>
          <p className="text-xs text-slate-600" data-testid="last-updated">
            Last updated: {lastUpdatedAt ?? "unknown"} · Auto-refresh:{" "}
            {paused ? "paused" : `every ${refreshSeconds}s`}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onTogglePause}
            data-testid="toggle-refresh-btn"
            className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
          >
            {paused ? "Resume refresh" : "Pause refresh"}
          </button>
          <button
            type="button"
            onClick={onManualRefresh}
            className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
          >
            Refresh now
          </button>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          data-testid="overview-error"
          className="mt-4 rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-900"
        >
          Backend unreachable: {error} (last updated: {lastUpdatedAt ?? "never"})
        </div>
      )}

      {/* Service Status Card */}
      <div className="mt-4 rounded-lg border border-slate-200 bg-white p-4 shadow-xs">
        <h3 className="text-sm font-semibold text-slate-900">Service Status</h3>
        <dl className="mt-3 grid grid-cols-2 gap-4 text-sm sm:grid-cols-5">
          <div>
            <dt className="text-xs text-slate-600">Health</dt>
            <dd className="font-semibold text-slate-900">{healthStatus ?? "unknown"}</dd>
          </div>
          <div>
            <dt className="text-xs text-slate-600">Active Config</dt>
            <dd className="font-semibold text-slate-900">
              {activeConfig ? `v${activeConfig.version}` : "unknown"}
            </dd>
          </div>
          <div>
            <dt className="text-xs text-slate-600">Observed Requests</dt>
            <dd className="font-semibold text-slate-900">
              {metrics ? metrics.request_count : telemetry.length}
            </dd>
          </div>
          <div>
            <dt className="text-xs text-slate-600">Open Incidents</dt>
            <dd className="font-semibold text-slate-900">{incidents.length}</dd>
          </div>
          <div>
            <dt className="text-xs text-slate-600">Aggregate Cost</dt>
            <dd className="font-semibold text-slate-900" data-testid="aggregate-cost-val">
              {costText}
            </dd>
          </div>
        </dl>
      </div>

      {/* 6 Dashboard-Computed Recharts Metric Panels */}
      <div className="mt-6 grid gap-5 lg:grid-cols-2">
        <MetricPanel
          testId="panel-latency"
          title="Latency p95 & p50 (ms)"
          aggregationNote="Dashboard-computed nearest-rank p95 and p50 grouped by UTC minute bucket."
          dataSource={dataSource}
          windowMinutes={windowMinutes}
          sampleCount={agg.sampleCount}
          hasEnoughData={agg.hasEnoughData}
          summaryText={
            agg.hasEnoughData
              ? `Chart summary: ${agg.sampleCount} events shown; p50=${agg.overallP50Ms} ms, p95=${agg.overallP95Ms} ms.`
              : `Chart summary: ${agg.sampleCount} events (not enough data).`
          }
        >
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={agg.buckets}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="bucket" stroke="#475569" fontSize={11} />
              <YAxis stroke="#475569" fontSize={11} unit="ms" />
              <Tooltip />
              <Legend />
              {renderVersionMarkers(agg.configMarkers)}
              <Line
                type="monotone"
                dataKey="p95_ms"
                name="p95 (ms)"
                stroke="#4338ca"
                strokeWidth={2}
                isAnimationActive={false}
              />
              <Line
                type="monotone"
                dataKey="p50_ms"
                name="p50 (ms)"
                stroke="#0ea5e9"
                strokeWidth={2}
                isAnimationActive={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </MetricPanel>

        <MetricPanel
          testId="panel-rpm"
          title="Requests per Minute"
          aggregationNote="Dashboard-computed count of telemetry events per UTC minute bucket."
          dataSource={dataSource}
          windowMinutes={windowMinutes}
          sampleCount={agg.sampleCount}
          hasEnoughData={agg.hasEnoughData}
          summaryText={
            agg.hasEnoughData
              ? `Chart summary: ${agg.sampleCount} total events across ${agg.buckets.length} minute bucket(s).`
              : `Chart summary: ${agg.sampleCount} events (not enough data).`
          }
        >
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={agg.buckets}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="bucket" stroke="#475569" fontSize={11} />
              <YAxis stroke="#475569" fontSize={11} />
              <Tooltip />
              {renderVersionMarkers(agg.configMarkers)}
              <Bar
                dataKey="request_count"
                name="Requests/min"
                fill="#4f46e5"
                isAnimationActive={false}
              />
            </BarChart>
          </ResponsiveContainer>
        </MetricPanel>

        <MetricPanel
          testId="panel-errors"
          title="Error & Rate-Limited Share (%)"
          aggregationNote="Dashboard-computed percentage of events with status=error and error_category=rate_limit."
          dataSource={dataSource}
          windowMinutes={windowMinutes}
          sampleCount={agg.sampleCount}
          hasEnoughData={agg.hasEnoughData}
          summaryText={
            agg.hasEnoughData
              ? `Chart summary: error share=${agg.overallErrorSharePct}%, rate-limited share=${agg.overallRateLimitSharePct}%.`
              : `Chart summary: ${agg.sampleCount} events (not enough data).`
          }
        >
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={agg.buckets}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="bucket" stroke="#475569" fontSize={11} />
              <YAxis stroke="#475569" fontSize={11} unit="%" domain={[0, 100]} />
              <Tooltip />
              <Legend />
              {renderVersionMarkers(agg.configMarkers)}
              <Line
                type="monotone"
                dataKey="error_share_pct"
                name="Error %"
                stroke="#dc2626"
                strokeWidth={2}
                isAnimationActive={false}
              />
              <Line
                type="monotone"
                dataKey="rate_limit_share_pct"
                name="Rate-limited %"
                stroke="#f59e0b"
                strokeWidth={2}
                isAnimationActive={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </MetricPanel>

        <MetricPanel
          testId="panel-tokens"
          title="Tokens per Task"
          aggregationNote="Dashboard-computed mean (tokens_in + tokens_out) per event; shows unknown when any token count is null."
          dataSource={dataSource}
          windowMinutes={windowMinutes}
          sampleCount={agg.sampleCount}
          hasEnoughData={agg.hasEnoughData && agg.overallTokensPerTask !== null}
          summaryText={
            agg.overallTokensPerTask === null
              ? "Chart summary: tokens per task is unknown."
              : `Chart summary: mean tokens per event=${tokensText}.`
          }
        >
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={agg.buckets}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="bucket" stroke="#475569" fontSize={11} />
              <YAxis stroke="#475569" fontSize={11} />
              <Tooltip />
              {renderVersionMarkers(agg.configMarkers)}
              <Line
                type="monotone"
                dataKey="tokens_per_task"
                name="Tokens/task"
                stroke="#0f766e"
                strokeWidth={2}
                isAnimationActive={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </MetricPanel>

        <MetricPanel
          testId="panel-cache"
          title="Cache Hit Rate (%)"
          aggregationNote="Dashboard-computed percentage of events with cache_hit=true."
          dataSource={dataSource}
          windowMinutes={windowMinutes}
          sampleCount={agg.sampleCount}
          hasEnoughData={agg.hasEnoughData}
          summaryText={
            agg.hasEnoughData
              ? `Chart summary: cache hit rate=${agg.overallCacheHitRatePct}%.`
              : `Chart summary: ${agg.sampleCount} events (not enough data).`
          }
        >
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={agg.buckets}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="bucket" stroke="#475569" fontSize={11} />
              <YAxis stroke="#475569" fontSize={11} unit="%" domain={[0, 100]} />
              <Tooltip />
              {renderVersionMarkers(agg.configMarkers)}
              <Line
                type="monotone"
                dataKey="cache_hit_rate_pct"
                name="Cache hit %"
                stroke="#16a34a"
                strokeWidth={2}
                isAnimationActive={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </MetricPanel>

        <MetricPanel
          testId="panel-iterations"
          title="Iterations per Task"
          aggregationNote="Dashboard-computed mean iterations per event."
          dataSource={dataSource}
          windowMinutes={windowMinutes}
          sampleCount={agg.sampleCount}
          hasEnoughData={agg.hasEnoughData}
          summaryText={
            agg.hasEnoughData
              ? `Chart summary: mean iterations=${agg.overallIterationsPerTask}.`
              : `Chart summary: ${agg.sampleCount} events (not enough data).`
          }
        >
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={agg.buckets}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="bucket" stroke="#475569" fontSize={11} />
              <YAxis stroke="#475569" fontSize={11} />
              <Tooltip />
              {renderVersionMarkers(agg.configMarkers)}
              <Line
                type="monotone"
                dataKey="iterations_per_task"
                name="Iterations/task"
                stroke="#7c3aed"
                strokeWidth={2}
                isAnimationActive={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </MetricPanel>
      </div>
    </section>
  );
}
