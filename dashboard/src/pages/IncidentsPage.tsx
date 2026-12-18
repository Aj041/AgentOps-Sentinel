import { useState } from "react";
import type { DataSourceKind, Incident, IncidentState } from "../api/types";
import { DataSourceBadge } from "../components/DataSourceBadge";
import { ExpandableText } from "../components/ExpandableText";
import { FixtureBanner } from "../components/FixtureBanner";
import { IncidentStatusChip } from "../components/IncidentStatusChip";

const FILTER_STATES: ReadonlyArray<IncidentState> = [
  "DETECTED",
  "INVESTIGATING",
  "PROPOSED",
  "REPLAYED",
  "REJECTED",
  "AWAITING_APPROVAL",
  "APPLIED",
  "VERIFYING",
  "RESOLVED",
  "ROLLED_BACK",
  "REVIEW_REQUIRED",
];

export interface IncidentsPageProps {
  loading: boolean;
  error: string | null;
  useFixtures: boolean;
  dataSource: DataSourceKind;
  incidents: Incident[];
  refreshSeconds: number;
  paused: boolean;
  lastUpdatedAt: string | null;
  onTogglePause: () => void;
  onManualRefresh: () => void;
  onSelectIncident: (incident: Incident) => void;
}

/** Incidents list page with status filter, newest-first sorting, and polling controls. */
export function IncidentsPage({
  loading,
  error,
  useFixtures,
  dataSource,
  incidents,
  refreshSeconds,
  paused,
  lastUpdatedAt,
  onTogglePause,
  onManualRefresh,
  onSelectIncident,
}: IncidentsPageProps) {
  const [statusFilter, setStatusFilter] = useState<IncidentState | "">("");

  if (loading && incidents.length === 0) {
    return (
      <p data-testid="incidents-loading" className="text-sm text-slate-600">
        Loading incidents...
      </p>
    );
  }

  const filtered = incidents
    .filter((inc) => (statusFilter ? inc.state === statusFilter : true))
    .sort((a, b) => b.detected_at.localeCompare(a.detected_at));

  return (
    <section aria-labelledby="incidents-heading">
      <FixtureBanner visible={useFixtures} />

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 id="incidents-heading" className="text-xl font-semibold text-slate-900">
            Incidents
          </h2>
          <p className="text-xs text-slate-600" data-testid="incidents-last-updated">
            Last updated: {lastUpdatedAt ?? "unknown"} · Auto-refresh:{" "}
            {paused ? "paused" : `every ${refreshSeconds}s`}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor="incident-status-filter" className="text-xs font-medium text-slate-700">
            Status:
          </label>
          <select
            id="incident-status-filter"
            data-testid="incident-status-filter"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value as IncidentState | "")}
            className="rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 focus-visible:outline-2 focus-visible:outline-indigo-600"
          >
            <option value="">All statuses ({incidents.length})</option>
            {FILTER_STATES.map((st) => (
              <option key={st} value={st}>
                {st}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={onTogglePause}
            className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-indigo-600"
          >
            {paused ? "Resume refresh" : "Pause refresh"}
          </button>
          <button
            type="button"
            onClick={onManualRefresh}
            className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-indigo-600"
          >
            Refresh now
          </button>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          data-testid="incidents-error"
          className="mt-4 rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-900"
        >
          Backend unreachable: {error} (last updated: {lastUpdatedAt ?? "never"})
        </div>
      )}

      {filtered.length === 0 ? (
        <div
          data-testid="incidents-empty"
          className="mt-6 rounded-lg border border-dashed border-slate-300 bg-white p-8 text-center text-sm text-slate-600"
        >
          No incidents match the current filter.
        </div>
      ) : (
        <div className="mt-4 overflow-x-auto rounded-lg border border-slate-200 bg-white shadow-xs">
          <table className="min-w-full divide-y divide-slate-200 text-left text-sm">
            <thead className="bg-slate-50 text-xs font-semibold uppercase tracking-wide text-slate-600">
              <tr>
                <th scope="col" className="px-4 py-3">Kind</th>
                <th scope="col" className="px-4 py-3">Status</th>
                <th scope="col" className="px-4 py-3">Detected (UTC)</th>
                <th scope="col" className="px-4 py-3">Config</th>
                <th scope="col" className="px-4 py-3">Data Source</th>
                <th scope="col" className="px-4 py-3">Summary</th>
                <th scope="col" className="px-4 py-3">Details</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {filtered.map((inc) => (
                <tr key={inc.incident_id} className="hover:bg-slate-50">
                  <td className="px-4 py-3 font-medium text-slate-900">
                    {inc.category}
                  </td>
                  <td className="px-4 py-3">
                    <IncidentStatusChip state={inc.state} />
                  </td>
                  <td className="px-4 py-3 font-mono text-xs text-slate-700">
                    {inc.detected_at || "unknown"}
                  </td>
                  <td className="px-4 py-3 text-slate-800">
                    {inc.config_version !== null ? `v${inc.config_version}` : "unknown"}
                  </td>
                  <td className="px-4 py-3">
                    <DataSourceBadge source={dataSource} />
                  </td>
                  <td className="max-w-xs px-4 py-3 text-xs text-slate-700">
                    <ExpandableText text={inc.summary} maxLength={90} />
                  </td>
                  <td className="px-4 py-3">
                    <button
                      type="button"
                      onClick={() => onSelectIncident(inc)}
                      data-testid={`inspect-incident-${inc.incident_id}`}
                      className="rounded border border-indigo-300 bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-900 hover:bg-indigo-100 focus-visible:outline-2 focus-visible:outline-indigo-600"
                    >
                      Inspect
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
