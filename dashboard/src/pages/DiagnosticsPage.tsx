import { useState } from "react";
import { downloadRedactedEvidenceBundle } from "../api/client";
import type {
  ActiveConfig,
  DataSourceKind,
  EvidenceBundleResult,
  SelfMonitoringStatus,
  UsageSummaryStatus,
} from "../api/types";
import { DataSourceBadge } from "../components/DataSourceBadge";
import { FixtureBanner } from "../components/FixtureBanner";

export interface DiagnosticsPageProps {
  useFixtures: boolean;
  dataSource: DataSourceKind;
  healthStatus: string | null;
  readyStatus: string | null;
  activeConfig: ActiveConfig | null;
  selfMonitoring?: SelfMonitoringStatus | null;
  usageSummary?: UsageSummaryStatus | null;
  lastUpdatedAt: string | null;
  error: string | null;
  onDownloadBundle?: () => Promise<EvidenceBundleResult>;
}

function triggerJsonDownload(filename: string, payload: Record<string, unknown>): void {
  if (typeof window === "undefined" || typeof document === "undefined") {
    return;
  }
  const blob = new Blob([JSON.stringify(payload, null, 2)], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

/** Diagnostics page: live health/readiness, self-monitoring, usage by data source, and redacted evidence download. */
export function DiagnosticsPage({
  useFixtures,
  dataSource,
  healthStatus,
  readyStatus,
  activeConfig,
  selfMonitoring = null,
  usageSummary = null,
  lastUpdatedAt,
  error,
  onDownloadBundle = downloadRedactedEvidenceBundle,
}: DiagnosticsPageProps) {
  const [downloading, setDownloading] = useState(false);
  const [bundleMessage, setBundleMessage] = useState<string | null>(null);
  const [bundleError, setBundleError] = useState<string | null>(null);
  const [lastBundleCapturedAt, setLastBundleCapturedAt] = useState<string | null>(null);

  const captureTimestamp =
    selfMonitoring?.captured_at ?? usageSummary?.captured_at ?? lastUpdatedAt ?? "unknown";

  const topology = [
    {
      service: "sentinel-backend",
      urlClass: "proxy-forwarded (/api/v1/*)",
      status:
        healthStatus === "ok" && readyStatus === "ready"
          ? "PASS (healthy & ready)"
          : healthStatus === "ok"
            ? "DEGRADED (ready check pending)"
            : "UNKNOWN / UNREACHABLE",
    },
    {
      service: "dashboard-proxy",
      urlClass: "same-origin (server-side auth, allow-listed)",
      status: error ? "FAIL" : "PASS",
    },
    {
      service: "target-app",
      urlClass: "internal (checked via bench/check_deploy.py)",
      status: "SKIPPED (not directly queried by browser)",
    },
  ];

  async function handleDownloadBundle() {
    setDownloading(true);
    setBundleError(null);
    setBundleMessage(null);
    try {
      const result = await onDownloadBundle();
      if (result.error || !result.payload) {
        setBundleError(result.error ?? "Failed to download redacted evidence bundle.");
      } else {
        const filename = result.filename ?? "sentinel-evidence.json";
        triggerJsonDownload(filename, result.payload);
        setLastBundleCapturedAt(result.capturedAt);
        setBundleMessage(
          `Downloaded redacted evidence bundle (${filename}) captured at ${result.capturedAt ?? "unknown"}.`
        );
      }
    } catch (err) {
      setBundleError(err instanceof Error ? err.message : "Evidence download failed.");
    } finally {
      setDownloading(false);
    }
  }

  return (
    <section aria-labelledby="diagnostics-heading">
      <FixtureBanner visible={useFixtures} />

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="diagnostics-heading" className="text-xl font-semibold text-slate-900">
            Diagnostics
          </h2>
          <p className="text-xs text-slate-600" data-testid="diagnostics-capture-time">
            Captured at: {captureTimestamp}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <DataSourceBadge source={dataSource} />
          <button
            type="button"
            onClick={() => {
              void handleDownloadBundle();
            }}
            disabled={downloading}
            data-testid="download-evidence-btn"
            className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white shadow-xs hover:bg-slate-800 focus:outline-2 focus:outline-offset-2 focus:outline-slate-900 disabled:opacity-50"
          >
            {downloading ? "Capturing bundle…" : "Download Redacted Evidence Bundle"}
          </button>
        </div>
      </div>

      {bundleMessage && (
        <div
          role="status"
          data-testid="evidence-download-status"
          className="mt-4 rounded-md border border-emerald-300 bg-emerald-50 p-3 text-xs text-emerald-900"
        >
          {bundleMessage}
          {lastBundleCapturedAt && (
            <span className="ml-1 font-mono">({lastBundleCapturedAt})</span>
          )}
        </div>
      )}

      {bundleError && (
        <div
          role="alert"
          data-testid="evidence-download-error"
          className="mt-4 rounded-md border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900"
        >
          {bundleError}
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="mt-4 rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-900"
        >
          Diagnostics check error: {error}
        </div>
      )}

      {/* Service Topology List */}
      <div className="mt-5 rounded-lg border border-slate-200 bg-white p-5 shadow-xs">
        <h3 className="text-base font-semibold text-slate-900">Service Status &amp; Topology</h3>
        <div className="mt-3 overflow-x-auto">
          <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
            <thead className="bg-slate-50 font-semibold uppercase tracking-wide text-slate-600">
              <tr>
                <th className="px-3 py-2">Service</th>
                <th className="px-3 py-2">URL Class</th>
                <th className="px-3 py-2">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {topology.map((row) => (
                <tr key={row.service}>
                  <td className="px-3 py-2 font-medium text-slate-900">{row.service}</td>
                  <td className="px-3 py-2 text-slate-700">{row.urlClass}</td>
                  <td className="px-3 py-2 font-mono text-slate-800">{row.status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-3 text-xs text-slate-600">
          Active config version observed via proxy:{" "}
          <strong>{activeConfig ? `v${activeConfig.version}` : "unknown"}</strong>
        </p>
      </div>

      {/* Sentinel Self-Monitoring */}
      <div
        data-testid="self-monitoring-card"
        className="mt-5 rounded-lg border border-slate-200 bg-white p-5 shadow-xs"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-base font-semibold text-slate-900">
            Sentinel Self-Monitoring
          </h3>
          <span className="text-xs text-slate-500">
            Captured: {selfMonitoring?.captured_at ?? captureTimestamp}
          </span>
        </div>

        {selfMonitoring?.available && selfMonitoring.data ? (
          <div className="mt-3 space-y-3">
            <dl className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="rounded-md border border-slate-200 bg-slate-50 p-3">
                <dt className="text-xs font-medium text-slate-600">Detector loop last run</dt>
                <dd className="mt-1 font-mono text-sm text-slate-900">
                  {selfMonitoring.data.detector_loop_last_run ?? "not available yet"}
                </dd>
              </div>
              <div className="rounded-md border border-slate-200 bg-slate-50 p-3">
                <dt className="text-xs font-medium text-slate-600">Investigation failures</dt>
                <dd className="mt-1 font-mono text-sm text-slate-900">
                  {selfMonitoring.data.investigation_failures ?? "not available yet"}
                </dd>
              </div>
              <div className="rounded-md border border-slate-200 bg-slate-50 p-3">
                <dt className="text-xs font-medium text-slate-600">LLM budget exhaustion count</dt>
                <dd className="mt-1 font-mono text-sm text-slate-900">
                  {selfMonitoring.data.llm_budget_exhausted_count ?? "not available yet"}
                </dd>
              </div>
            </dl>
            <div>
              <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-600">
                Stage Timings (ms)
              </h4>
              {selfMonitoring.data.stage_timings_ms &&
              Object.keys(selfMonitoring.data.stage_timings_ms).length > 0 ? (
                <dl className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4">
                  {Object.entries(selfMonitoring.data.stage_timings_ms).map(
                    ([stage, ms]) => (
                      <div
                        key={stage}
                        className="rounded border border-slate-200 px-2.5 py-1.5 text-xs"
                      >
                        <dt className="text-slate-600">{stage}</dt>
                        <dd className="font-mono font-medium text-slate-900">
                          {ms !== null ? `${ms} ms` : "unknown"}
                        </dd>
                      </div>
                    )
                  )}
                </dl>
              ) : (
                <p className="mt-1 text-xs text-slate-600">not available yet</p>
              )}
            </div>
          </div>
        ) : (
          <p className="mt-2 text-sm text-slate-600">
            not available yet — backend endpoint <code>/v1/admin/self</code> is not
            exposed in the current API contract (detector loop last run, investigation
            failures, LLM budget exhaustion count, and stage timings will appear here
            once available).
          </p>
        )}
      </div>

      {/* Usage by Data Source */}
      <div
        data-testid="usage-by-source-card"
        className="mt-5 rounded-lg border border-slate-200 bg-white p-5 shadow-xs"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-base font-semibold text-slate-900">
            Usage by Data Source
          </h3>
          <span className="text-xs text-slate-500">
            Captured: {usageSummary?.captured_at ?? captureTimestamp}
          </span>
        </div>

        {usageSummary?.available && usageSummary.by_data_source.length > 0 ? (
          <div className="mt-3 overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 font-semibold uppercase tracking-wide text-slate-600">
                <tr>
                  <th className="px-3 py-2">Data Source</th>
                  <th className="px-3 py-2">LLM Calls</th>
                  <th className="px-3 py-2">Tokens In</th>
                  <th className="px-3 py-2">Tokens Out</th>
                  <th className="px-3 py-2">Estimated Cost</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {usageSummary.by_data_source.map((row) => (
                  <tr key={row.data_source}>
                    <td className="px-3 py-2 font-mono font-medium text-slate-900">
                      {row.data_source}
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-800">
                      {row.llm_calls !== null ? row.llm_calls : "unknown"}
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-800">
                      {row.tokens_in !== null ? row.tokens_in : "unknown"}
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-800">
                      {row.tokens_out !== null ? row.tokens_out : "unknown"}
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-800">
                      {row.estimated_cost !== null
                        ? `$${row.estimated_cost.toFixed(4)}`
                        : "unknown"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="mt-2 text-sm text-slate-600">
            not available yet — backend endpoint <code>/v1/admin/usage</code> is not
            exposed in the current API contract. Unknown costs are never reported as 0.
          </p>
        )}
      </div>

      {/* Infrastructure Notes */}
      <div className="mt-5 rounded-lg border border-slate-200 bg-white p-5 shadow-xs">
        <h3 className="text-base font-semibold text-slate-900">
          Infrastructure Notes (Infriqa &amp; Local Evidence)
        </h3>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-slate-700">
          <li>
            Architecture Revision 1 was designed and saved in Infriqa Studio; application
            implementation was built locally with VS Code + Codex.
          </li>
          <li>
            Local Docker Compose verification: non-root UID 10001, persistent SQLite
            volume mounted at /app/data, healthcheck passing.
          </li>
          <li>
            Infriqa Managed preview preflight status is recorded in
            docs/evidence/infriqa_preflight.md.
          </li>
        </ul>
      </div>
    </section>
  );
}
