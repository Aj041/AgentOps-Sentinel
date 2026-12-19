import type {
  ActiveConfig,
  AuditEntry,
  DataSourceKind,
  Incident,
  IncidentState,
  IncidentTimelineEntry,
  InvestigationReport,
  ReplayReport,
  VerificationReport,
} from "../api/types";
import { ApprovalControlsSection } from "../components/ApprovalControlsSection";
import { DataSourceBadge } from "../components/DataSourceBadge";
import { ExpandableText } from "../components/ExpandableText";
import { FixtureBanner } from "../components/FixtureBanner";
import { IncidentStatusChip } from "../components/IncidentStatusChip";
import { InvestigationSection } from "../components/InvestigationSection";
import { ReplayReportSection } from "../components/ReplayReportSection";
import { VerificationAuditSection } from "../components/VerificationAuditSection";

const MAIN_PATH: ReadonlyArray<IncidentState> = [
  "DETECTED",
  "INVESTIGATING",
  "PROPOSED",
  "REPLAYED",
  "AWAITING_APPROVAL",
  "APPLIED",
  "VERIFYING",
  "RESOLVED",
];

const NEXT_ALLOWED: Record<IncidentState, string> = {
  DETECTED: "INVESTIGATING",
  INVESTIGATING: "PROPOSED (or REVIEW_REQUIRED)",
  PROPOSED: "REPLAYED",
  REPLAYED: "AWAITING_APPROVAL (or REJECTED)",
  REJECTED: "Terminal (no further transition)",
  AWAITING_APPROVAL: "APPLIED (or REJECTED)",
  APPLIED: "VERIFYING",
  VERIFYING: "RESOLVED (or ROLLED_BACK)",
  RESOLVED: "Terminal (recovered)",
  ROLLED_BACK: "Terminal (rolled back)",
  REVIEW_REQUIRED: "Operator review required",
};

function formatValue(value: unknown): string {
  if (value === null || value === undefined || value === "") {
    return "unknown";
  }
  if (Array.isArray(value)) {
    return value.length === 0 ? "unknown" : value.join(", ");
  }
  if (typeof value === "object") {
    const str = JSON.stringify(value);
    return str === "{}" ? "unknown" : str;
  }
  return String(value);
}

export interface IncidentDetailPageProps {
  incident: Incident;
  timeline: IncidentTimelineEntry[];
  loadingTimeline: boolean;
  investigationReport?: InvestigationReport | null;
  replayReport?: ReplayReport | null;
  verificationReport?: VerificationReport | null;
  auditEntries?: AuditEntry[];
  activeConfig?: ActiveConfig | null;
  error: string | null;
  useFixtures: boolean;
  dataSource: DataSourceKind;
  onBack: () => void;
}

/** Read-only Incident Detail page: lifecycle stepper, evidence, timeline, proposal diff, replay, approval, verification, and audit. */
export function IncidentDetailPage({
  incident,
  timeline,
  loadingTimeline,
  investigationReport = null,
  replayReport = null,
  verificationReport = null,
  auditEntries = [],
  activeConfig = null,
  error,
  useFixtures,
  dataSource,
  onBack,
}: IncidentDetailPageProps) {
  const mainIdx = MAIN_PATH.indexOf(incident.state);
  const reachedIndex =
    mainIdx >= 0
      ? mainIdx
      : incident.state === "REJECTED"
        ? MAIN_PATH.indexOf("REPLAYED")
        : incident.state === "ROLLED_BACK"
          ? MAIN_PATH.indexOf("VERIFYING")
          : 0;

  const baseline = incident.baseline ?? {};
  const observed = incident.observed ?? {};
  const requestIds = Array.isArray(observed["request_ids"])
    ? (observed["request_ids"] as string[])
    : [];

  return (
    <section aria-labelledby="incident-detail-heading">
      <FixtureBanner visible={useFixtures} />

      <button
        type="button"
        onClick={onBack}
        className="mb-4 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-indigo-600"
      >
        ← Back to Incidents
      </button>

      {error && (
        <div
          role="alert"
          className="mb-4 rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-900"
        >
          Error loading incident details: {error}
        </div>
      )}

      <div className="rounded-lg border border-slate-200 bg-white p-5 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2
              id="incident-detail-heading"
              className="text-lg font-semibold text-slate-900"
            >
              Incident: {incident.category}
            </h2>
            <p className="font-mono text-xs text-slate-600">{incident.incident_id}</p>
          </div>
          <div className="flex items-center gap-2">
            <DataSourceBadge source={dataSource} />
            <IncidentStatusChip state={incident.state} />
          </div>
        </div>

        <p className="mt-3 text-sm text-slate-800">
          <ExpandableText text={incident.summary} maxLength={120} />
        </p>

        {/* Lifecycle Stepper */}
        <div className="mt-5" data-testid="lifecycle-stepper">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-600">
            Lifecycle Progress — Next allowed: {NEXT_ALLOWED[incident.state]}
          </h3>
          <ol className="mt-2 flex flex-wrap items-center gap-2">
            {MAIN_PATH.map((step, idx) => {
              const isCurrent = step === incident.state;
              const isReached = idx <= reachedIndex;
              return (
                <li
                  key={step}
                  className={`rounded border px-2 py-1 text-xs font-medium ${
                    isCurrent
                      ? "border-indigo-700 bg-indigo-600 text-white"
                      : isReached
                        ? "border-emerald-300 bg-emerald-50 text-emerald-900"
                        : "border-slate-200 bg-slate-50 text-slate-500"
                  }`}
                >
                  {step}
                </li>
              );
            })}
            {(incident.state === "REJECTED" ||
              incident.state === "ROLLED_BACK" ||
              incident.state === "REVIEW_REQUIRED") && (
              <li className="rounded border-2 border-dashed border-rose-600 bg-rose-50 px-2 py-1 text-xs font-semibold text-rose-900">
                Branch: {incident.state}
              </li>
            )}
          </ol>
        </div>
      </div>

      {/* Detector Evidence Cards */}
      <div className="mt-6" data-testid="evidence-section">
        <h3 className="text-base font-semibold text-slate-900">Detector Evidence</h3>
        <div className="mt-3 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-lg border border-slate-200 bg-white p-4">
            <p className="text-xs text-slate-600">Baseline vs Observed p95 (ms)</p>
            <p className="mt-1 text-sm font-semibold text-slate-900">
              {formatValue(baseline["p95_ms"])} → {formatValue(observed["p95_ms"])}
            </p>
          </div>
          <div className="rounded-lg border border-slate-200 bg-white p-4">
            <p className="text-xs text-slate-600">Samples / Occurrences</p>
            <p className="mt-1 text-sm font-semibold text-slate-900">
              {formatValue(observed["samples"])} samples · {incident.occurrence_count} occurrences
            </p>
          </div>
          <div className="rounded-lg border border-slate-200 bg-white p-4">
            <p className="text-xs text-slate-600">Config Version</p>
            <p className="mt-1 text-sm font-semibold text-slate-900">
              {incident.config_version !== null ? `v${incident.config_version}` : "unknown"}
            </p>
          </div>
          <div className="rounded-lg border border-slate-200 bg-white p-4">
            <p className="text-xs text-slate-600">Example Request / Event IDs</p>
            <p className="mt-1 break-all font-mono text-xs text-slate-800">
              <ExpandableText
                text={
                  requestIds.length > 0
                    ? requestIds.join(", ")
                    : incident.event_ids.join(", ")
                }
                maxLength={60}
              />
            </p>
          </div>
        </div>
      </div>

      {/* Investigation Timeline & Proposal Diff */}
      <InvestigationSection
        report={investigationReport}
        activeConfig={activeConfig}
      />

      {/* Replay Verification Report */}
      <ReplayReportSection
        report={replayReport}
        incident={incident}
        activeConfig={activeConfig}
      />

      {/* Two-Step Human Approval & Apply Controls (AWAITING_APPROVAL only) */}
      <ApprovalControlsSection
        incident={incident}
        investigationReport={investigationReport}
        replayReport={replayReport}
        activeConfig={activeConfig}
        dataSource={dataSource}
      />

      {/* Live Verification, Rollback Details & Immutable Audit History */}
      <VerificationAuditSection
        incident={incident}
        verificationReport={verificationReport}
        auditEntries={auditEntries}
      />

      {/* Transitions / Timeline Table */}
      <div className="mt-6" data-testid="transitions-section">
        <h3 className="text-base font-semibold text-slate-900">
          Timeline &amp; Transitions
        </h3>
        {loadingTimeline ? (
          <p className="mt-2 text-sm text-slate-600">Loading timeline...</p>
        ) : timeline.length === 0 ? (
          <p className="mt-2 text-sm text-slate-600">No transition records available.</p>
        ) : (
          <div className="mt-3 overflow-x-auto rounded-lg border border-slate-200 bg-white shadow-xs">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 font-semibold uppercase tracking-wide text-slate-600">
                <tr>
                  <th scope="col" className="px-4 py-2.5">From</th>
                  <th scope="col" className="px-4 py-2.5">To / Event</th>
                  <th scope="col" className="px-4 py-2.5">Actor</th>
                  <th scope="col" className="px-4 py-2.5">Reason / Details</th>
                  <th scope="col" className="px-4 py-2.5">Time (UTC)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {timeline.map((entry) => {
                  const fromState = formatValue(entry.details["from_state"]);
                  const toState =
                    entry.details["to_state"] != null
                      ? String(entry.details["to_state"])
                      : entry.event_type;
                  const actor = formatValue(entry.details["actor"]);
                  const reason =
                    entry.details["reason"] != null
                      ? String(entry.details["reason"])
                      : JSON.stringify(entry.details);
                  return (
                    <tr key={entry.id}>
                      <td className="px-4 py-2.5 text-slate-700">{fromState}</td>
                      <td className="px-4 py-2.5 font-medium text-slate-900">{toState}</td>
                      <td className="px-4 py-2.5 text-slate-700">{actor}</td>
                      <td className="max-w-md px-4 py-2.5 text-slate-700">
                        <ExpandableText text={reason} maxLength={90} />
                      </td>
                      <td className="px-4 py-2.5 font-mono text-slate-600">
                        {entry.timestamp}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
