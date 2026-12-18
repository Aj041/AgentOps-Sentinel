import type { ActiveConfig, DataSourceKind } from "../api/types";
import { DataSourceBadge } from "../components/DataSourceBadge";
import { FixtureBanner } from "../components/FixtureBanner";

export interface DiagnosticsPageProps {
  useFixtures: boolean;
  dataSource: DataSourceKind;
  healthStatus: string | null;
  readyStatus: string | null;
  activeConfig: ActiveConfig | null;
  lastUpdatedAt: string | null;
  error: string | null;
}

/** Diagnostics page: live health/readiness checks, topology list, and self-monitoring status. */
export function DiagnosticsPage({
  useFixtures,
  dataSource,
  healthStatus,
  readyStatus,
  activeConfig,
  lastUpdatedAt,
  error,
}: DiagnosticsPageProps) {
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
      urlClass: "same-origin (server-side auth)",
      status: error ? "FAIL" : "PASS",
    },
    {
      service: "target-app",
      urlClass: "internal (checked via bench/check_deploy.py)",
      status: "SKIPPED (not directly queried by browser)",
    },
  ];

  return (
    <section aria-labelledby="diagnostics-heading">
      <FixtureBanner visible={useFixtures} />

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="diagnostics-heading" className="text-xl font-semibold text-slate-900">
            Diagnostics
          </h2>
          <p className="text-xs text-slate-600">
            Last checked: {lastUpdatedAt ?? "unknown"}
          </p>
        </div>
        <DataSourceBadge source={dataSource} />
      </div>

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
        <h3 className="text-base font-semibold text-slate-900">Service Topology</h3>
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
        <h3 className="text-base font-semibold text-slate-900">
          Sentinel Self-Monitoring
        </h3>
        <p className="mt-2 text-sm text-slate-600">
          not available yet — backend endpoint <code>/v1/admin/self</code> is not
          exposed in the current API contract.
        </p>
      </div>

      {/* Link-free Infrastructure Notes */}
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
