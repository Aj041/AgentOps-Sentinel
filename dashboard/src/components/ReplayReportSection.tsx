import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { ActiveConfig, Incident, ReplayMetricSet, ReplayReport } from "../api/types";
import { DataSourceBadge } from "./DataSourceBadge";

export interface ReplayReportSectionProps {
  report: ReplayReport | null;
  incident: Incident;
  activeConfig: ActiveConfig | null;
}

const METRIC_LABELS: ReadonlyArray<{
  key: keyof ReplayMetricSet;
  label: string;
  unit: string;
  isRate?: boolean;
}> = [
  { key: "p95_latency_ms", label: "p95 Latency", unit: "ms" },
  { key: "cache_hit_rate", label: "Cache Hit Rate", unit: "%", isRate: true },
  { key: "tokens_per_task", label: "Tokens / Task", unit: "tok" },
  { key: "completion_rate", label: "Completion Rate", unit: "%", isRate: true },
  { key: "success_rate", label: "Success Rate", unit: "%", isRate: true },
];

function formatMetric(val: number | null | undefined, isRate?: boolean, unit?: string): string {
  if (val === null || val === undefined) {
    return "unknown";
  }
  if (isRate) {
    return `${(val * 100).toFixed(1)}%`;
  }
  return unit ? `${val} ${unit}` : String(val);
}

/**
 * Read-only Replay Report view.
 *
 * Displays the backend's verdict and policy checks verbatim (never computes the
 * verdict in the browser). Failed checks are always visible by default.
 */
export function ReplayReportSection({
  report,
  incident,
  activeConfig,
}: ReplayReportSectionProps) {
  if (!report) {
    return (
      <div
        data-testid="replay-empty"
        className="mt-6 rounded-lg border border-dashed border-slate-300 bg-white p-5 text-sm text-slate-600"
      >
        No replay report available for this incident yet.
      </div>
    );
  }

  const failedChecks = report.checks.filter((c) => !c.passed);
  const hasUnknownOrUnevaluable = report.checks.some(
    (c) => c.observed === null || c.evaluable === false
  );
  const isRejected = report.verdict === "REJECTED";

  const activeChanged =
    activeConfig !== null &&
    incident.config_version !== null &&
    activeConfig.version !== incident.config_version;

  const activeChangeText =
    activeConfig === null || incident.config_version === null
      ? "Active config comparison unknown"
      : activeChanged
        ? `Active config version changed (v${incident.config_version} -> v${activeConfig.version})`
        : "No change applied";

  const presentMetrics = METRIC_LABELS.filter(
    (m) =>
      m.key in report.baseline_metrics || m.key in report.candidate_metrics
  );

  return (
    <section
      data-testid="replay-report-section"
      aria-labelledby="replay-report-heading"
      className="mt-6 space-y-5 rounded-lg border border-slate-200 bg-white p-5 shadow-xs"
    >
      {/* Mandatory controlled-test banner */}
      <div
        role="note"
        data-testid="replay-controlled-banner"
        className="rounded-md border border-sky-300 bg-sky-50 px-3.5 py-2 text-xs font-medium text-sky-950"
      >
        Replay is a controlled test on recorded inputs, not live traffic.
      </div>

      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 id="replay-report-heading" className="text-base font-semibold text-slate-900">
            Replay Verification Report
          </h3>
          <p className="mt-1 text-xs text-slate-600">
            Adapter: <span className="font-mono">{report.adapter_name}</span> (v
            {report.adapter_version}) · Cases: <strong>{report.case_count}</strong>{" "}
            (min target: {report.min_required_cases}) · Seed:{" "}
            <strong>{report.seed !== null ? report.seed : "unknown"}</strong>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <DataSourceBadge source={report.data_source} />
          <span
            data-testid="replay-verdict-chip"
            className={`inline-flex items-center gap-1 rounded-full px-3 py-1 text-xs font-semibold ${
              isRejected
                ? "border-2 border-dashed border-rose-700 bg-rose-100 text-rose-950"
                : "border-2 border-emerald-700 bg-emerald-100 text-emerald-950"
            }`}
          >
            <span aria-hidden="true">{isRejected ? "✕" : "✓"}</span>
            <span>{report.verdict}</span>
          </span>
        </div>
      </div>

      {/* REJECTED callout shown first with reason and active config status */}
      {isRejected && (
        <div
          role="alert"
          data-testid="replay-rejected-callout"
          className="rounded-md border-2 border-dashed border-rose-400 bg-rose-50 p-4 text-sm text-rose-950"
        >
          <p className="font-semibold">
            Rejected reason:{" "}
            <span className="font-mono">
              {report.rejection_reason ?? "policy_failed"}
            </span>
          </p>
          {failedChecks.length > 0 && (
            <p className="mt-1 text-xs">
              Failed checks: {failedChecks.map((c) => c.name).join(", ")}
            </p>
          )}
          <p className="mt-1.5 text-xs font-semibold" data-testid="replay-config-change-status">
            {activeChangeText}
          </p>
        </div>
      )}

      {hasUnknownOrUnevaluable && (
        <p
          data-testid="replay-fail-closed-note"
          className="rounded border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950"
        >
          Policy fails closed: unknown or not-evaluable checks cannot pass.
        </p>
      )}

      {/* Baseline vs Candidate Grouped Bar Comparison Charts */}
      <div className="grid gap-4 md:grid-cols-2">
        {presentMetrics.map((m) => {
          const bRaw = report.baseline_metrics[m.key];
          const cRaw = report.candidate_metrics[m.key];
          const bNum =
            bRaw === null || bRaw === undefined
              ? null
              : m.isRate
                ? Math.round(bRaw * 1000) / 10
                : bRaw;
          const cNum =
            cRaw === null || cRaw === undefined
              ? null
              : m.isRate
                ? Math.round(cRaw * 1000) / 10
                : cRaw;
          const chartData =
            bNum !== null || cNum !== null
              ? [{ metric: m.label, Baseline: bNum ?? 0, Candidate: cNum ?? 0 }]
              : [];

          return (
            <div
              key={m.key}
              data-testid={`replay-chart-${m.key}`}
              className="rounded border border-slate-200 p-3"
            >
              <h4 className="text-xs font-semibold text-slate-900">
                {m.label} (Baseline vs Candidate)
              </h4>
              {chartData.length === 0 ? (
                <p className="mt-3 text-xs text-slate-600">
                  Values are unknown — chart omitted.
                </p>
              ) : (
                <div className="mt-2 h-36 w-full" aria-label={`${m.label} comparison chart`}>
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={chartData}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                      <XAxis dataKey="metric" fontSize={11} />
                      <YAxis fontSize={11} />
                      <Tooltip />
                      <Legend />
                      <Bar dataKey="Baseline" fill="#64748b" isAnimationActive={false} />
                      <Bar dataKey="Candidate" fill="#4338ca" isAnimationActive={false} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              )}
              <table className="mt-2 w-full text-left text-xs text-slate-700">
                <thead>
                  <tr className="border-b border-slate-100 text-[11px] text-slate-500">
                    <th className="py-1">Baseline</th>
                    <th className="py-1">Candidate</th>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td className="py-1 font-mono">
                      {formatMetric(bRaw, m.isRate, m.unit)}
                    </td>
                    <td className="py-1 font-mono font-semibold text-slate-900">
                      {formatMetric(cRaw, m.isRate, m.unit)}
                    </td>
                  </tr>
                </tbody>
              </table>
              <p className="mt-1 text-[11px] text-slate-600">
                Summary: Baseline {formatMetric(bRaw, m.isRate, m.unit)} vs Candidate{" "}
                {formatMetric(cRaw, m.isRate, m.unit)}.
              </p>
            </div>
          );
        })}
      </div>

      {/* Policy Checks Table (always expanded; never hidden) */}
      <div data-testid="replay-checks-table">
        <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-600">
          Policy Checks (API Verdict Only)
        </h4>
        <div className="mt-2 overflow-x-auto rounded border border-slate-200">
          <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
            <thead className="bg-slate-50 font-semibold text-slate-600">
              <tr>
                <th className="px-3 py-2">Check</th>
                <th className="px-3 py-2">Observed</th>
                <th className="px-3 py-2">Target (Required)</th>
                <th className="px-3 py-2">Outcome</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {report.checks.map((chk) => (
                <tr key={chk.name} className={chk.passed ? "bg-white" : "bg-rose-50/50"}>
                  <td
                    className="px-3 py-2 font-mono text-slate-900"
                    title={chk.rule_description}
                  >
                    {chk.name}
                  </td>
                  <td className="px-3 py-2 font-mono text-slate-800">
                    {chk.evaluable === false
                      ? "not evaluable"
                      : chk.observed === null
                        ? "unknown"
                        : String(chk.observed)}
                  </td>
                  <td className="px-3 py-2 font-mono text-slate-700">
                    target: {String(chk.target)}
                  </td>
                  <td className="px-3 py-2 font-semibold">
                    {chk.passed ? (
                      <span className="text-emerald-800">✓ PASS</span>
                    ) : (
                      <span className="text-rose-800">✕ FAIL</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}
