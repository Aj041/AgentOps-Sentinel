import { useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { triggerManualRollback, type ApiActionResult } from "../api/client";
import type {
  AuditEntry,
  AuditEntryKind,
  Incident,
  VerificationReport,
} from "../api/types";
import { DataSourceBadge } from "./DataSourceBadge";

export interface VerificationAuditSectionProps {
  incident: Incident;
  verificationReport: VerificationReport | null;
  auditEntries: AuditEntry[];
  onManualRollback?: (
    appId: string,
    incidentId: string
  ) => Promise<ApiActionResult>;
}

const AUDIT_KINDS: ReadonlyArray<AuditEntryKind> = [
  "transition",
  "approval",
  "apply",
  "verification",
  "rollback",
];

const TERMINAL_MESSAGES: Record<string, string> = {
  RESOLVED:
    "Terminal state RESOLVED: Live verification passed on the applied configuration version.",
  ROLLED_BACK:
    "Terminal state ROLLED_BACK: Live verification failed and a new immutable rollback version restored prior settings.",
  REJECTED:
    "Terminal state REJECTED: Candidate remediation failed replay verification and was never applied.",
};

/**
 * Live Verification, Rollback Details, Manual Rollback (VERIFYING only), and Immutable Audit History.
 *
 * Displays backend verdicts verbatim (never computes verdicts in the browser;
 * never labels INCONCLUSIVE as success; never allows editing or deleting audit entries).
 */
export function VerificationAuditSection({
  incident,
  verificationReport,
  auditEntries,
  onManualRollback = triggerManualRollback,
}: VerificationAuditSectionProps) {
  const [auditFilter, setAuditFilter] = useState<AuditEntryKind | "">("");
  const [copied, setCopied] = useState(false);
  const [showRollbackConfirm, setShowRollbackConfirm] = useState(false);
  const [rollbackSubmitting, setRollbackSubmitting] = useState(false);
  const [rollbackMessage, setRollbackMessage] = useState<string | null>(null);

  const filteredAudit = auditFilter
    ? auditEntries.filter((e) => e.kind === auditFilter)
    : auditEntries;

  async function handleCopyAuditJson() {
    const json = JSON.stringify(filteredAudit, null, 2);
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(json);
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  }

  async function handleConfirmRollback() {
    if (rollbackSubmitting) return;
    setRollbackSubmitting(true);
    setRollbackMessage(null);
    try {
      const res = await onManualRollback(incident.app_id, incident.incident_id);
      if (res.status >= 200 && res.status < 300) {
        setRollbackMessage("Manual rollback requested via authenticated proxy.");
        setShowRollbackConfirm(false);
      } else {
        setRollbackMessage(
          `Manual rollback refused (HTTP ${res.status}): ${String(res.body.detail ?? "error")}`
        );
      }
    } catch (err) {
      setRollbackMessage(
        err instanceof Error ? err.message : "Manual rollback request failed"
      );
    } finally {
      setRollbackSubmitting(false);
    }
  }

  const terminalNote = TERMINAL_MESSAGES[incident.state];

  return (
    <div className="mt-6 space-y-6" data-testid="verification-audit-section">
      {/* Terminal State Summary */}
      {terminalNote && (
        <div
          role="status"
          data-testid="terminal-state-banner"
          className="rounded-md border border-slate-300 bg-slate-100 px-4 py-2.5 text-xs font-medium text-slate-900"
        >
          {terminalNote}
        </div>
      )}

      {/* Verification View */}
      {verificationReport && (
        <section
          data-testid="verification-card"
          aria-labelledby="verification-heading"
          className="space-y-4 rounded-lg border border-slate-200 bg-white p-5 shadow-xs"
        >
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h3 id="verification-heading" className="text-base font-semibold text-slate-900">
                Live Verification (Applied Config v{verificationReport.applied_version})
              </h3>
              <p className="mt-1 text-xs text-slate-600">
                Only telemetry events carrying applied config version{" "}
                <strong>v{verificationReport.applied_version}</strong> count toward live
                verification.
              </p>
            </div>
            <div className="flex items-center gap-2">
              <DataSourceBadge source={verificationReport.data_source} />
              <span
                data-testid="verification-verdict-badge"
                className={`rounded-full px-3 py-0.5 text-xs font-semibold ${
                  verificationReport.status === "PASS"
                    ? "border-2 border-emerald-700 bg-emerald-100 text-emerald-950"
                    : verificationReport.status === "FAIL"
                      ? "border-2 border-dashed border-rose-700 bg-rose-100 text-rose-950"
                      : verificationReport.status === "INCONCLUSIVE"
                        ? "border-2 border-dotted border-amber-700 bg-amber-100 text-amber-950"
                        : "border border-sky-500 bg-sky-100 text-sky-950"
                }`}
              >
                {verificationReport.status}
              </span>
            </div>
          </div>

          {/* Progress bar / sample counts */}
          <div className="rounded border border-slate-200 bg-slate-50 p-3 text-xs text-slate-800">
            <p data-testid="verification-sample-progress">
              Samples collected: <strong>{verificationReport.samples_collected}</strong> /{" "}
              <strong>{verificationReport.min_samples}</strong> required
              {verificationReport.time_left_seconds !== null &&
                verificationReport.status === "VERIFYING" && (
                  <span> · Time left: {verificationReport.time_left_seconds}s</span>
                )}
            </p>
            {verificationReport.status === "INCONCLUSIVE" && (
              <p
                data-testid="inconclusive-warning"
                className="mt-1 font-semibold text-amber-950"
              >
                Verification is inconclusive (insufficient applied-version samples);
                treated as failure by fail-closed policy.
              </p>
            )}
            {verificationReport.workload_shift_suspected && (
              <p
                data-testid="workload-shift-flag"
                className="mt-1 font-semibold text-rose-900"
              >
                ⚠ Workload shift suspected: live query distribution diverged from the
                replayed workload.
              </p>
            )}
          </div>

          {/* Per-Metric Observed vs Target Table */}
          <div className="overflow-x-auto rounded border border-slate-200">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 font-semibold text-slate-600">
                <tr>
                  <th className="px-3 py-2">Metric</th>
                  <th className="px-3 py-2">Observed</th>
                  <th className="px-3 py-2">Target</th>
                  <th className="px-3 py-2">Outcome</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {verificationReport.metrics.map((row) => (
                  <tr key={row.name}>
                    <td className="px-3 py-2 font-mono text-slate-900">{row.name}</td>
                    <td className="px-3 py-2 font-mono text-slate-800">
                      {row.observed === null ? "unknown" : String(row.observed)}
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-700">
                      target: {String(row.target)}
                    </td>
                    <td className="px-3 py-2 font-semibold">
                      {row.passed === true ? (
                        <span className="text-emerald-800">✓ PASS</span>
                      ) : row.passed === false ? (
                        <span className="text-rose-800">✕ FAIL</span>
                      ) : (
                        <span className="text-amber-800">PENDING / INCONCLUSIVE</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Manual Rollback Button ONLY when incident.state === VERIFYING */}
          {incident.state === "VERIFYING" && (
            <div className="pt-2" data-testid="manual-rollback-area">
              {rollbackMessage && (
                <p className="mb-2 text-xs font-medium text-slate-800">{rollbackMessage}</p>
              )}
              {!showRollbackConfirm ? (
                <button
                  type="button"
                  data-testid="manual-rollback-btn"
                  onClick={() => setShowRollbackConfirm(true)}
                  className="rounded-md border border-rose-500 bg-rose-50 px-3 py-1.5 text-xs font-semibold text-rose-900 hover:bg-rose-100"
                >
                  Trigger Manual Rollback
                </button>
              ) : (
                <div
                  role="dialog"
                  aria-modal="true"
                  data-testid="manual-rollback-dialog"
                  className="rounded-md border-2 border-rose-400 bg-rose-50 p-3 text-xs text-rose-950"
                >
                  <p className="font-semibold">
                    Confirm manual rollback of applied config v
                    {verificationReport.applied_version}?
                  </p>
                  <p className="mt-1">
                    This creates a new immutable version restoring the previous settings.
                  </p>
                  <div className="mt-2 flex gap-2">
                    <button
                      type="button"
                      data-testid="confirm-manual-rollback-btn"
                      disabled={rollbackSubmitting}
                      onClick={() => void handleConfirmRollback()}
                      className="rounded bg-rose-700 px-3 py-1 text-xs font-semibold text-white disabled:opacity-50"
                    >
                      {rollbackSubmitting ? "Rolling back..." : "Confirm Rollback"}
                    </button>
                    <button
                      type="button"
                      onClick={() => setShowRollbackConfirm(false)}
                      className="rounded border border-slate-300 bg-white px-3 py-1 text-xs text-slate-800"
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Rollback Details + 3-Version Before/After Chart */}
          {verificationReport.rollback && (
            <div
              data-testid="rollback-details-card"
              className="space-y-3 rounded-md border-2 border-dotted border-amber-500 bg-amber-50 p-4 text-xs text-amber-950"
            >
              <h4 className="text-sm font-semibold">Rollback Details</h4>
              <dl className="grid gap-2 sm:grid-cols-2">
                <div>
                  <dt className="text-amber-900">Failed Version</dt>
                  <dd className="font-mono font-semibold" data-testid="rollback-failed-ver">
                    v{verificationReport.rollback.failed_version}
                  </dd>
                </div>
                <div>
                  <dt className="text-amber-900">New Rollback Version Created</dt>
                  <dd className="font-mono font-semibold" data-testid="rollback-new-ver">
                    v{verificationReport.rollback.new_version} (restored from v
                    {verificationReport.rollback.restored_from_version})
                  </dd>
                </div>
                <div>
                  <dt className="text-amber-900">Reason</dt>
                  <dd className="font-mono">{verificationReport.rollback.reason}</dd>
                </div>
                <div>
                  <dt className="text-amber-900">Rolled Back At (UTC)</dt>
                  <dd className="font-mono">
                    {verificationReport.rollback.rolled_back_at}
                  </dd>
                </div>
              </dl>

              <div>
                <p className="font-semibold">Restored Content</p>
                <pre
                  data-testid="rollback-restored-json"
                  className="mt-1 overflow-x-auto rounded bg-slate-900 p-3 text-[11px] text-slate-100"
                >
                  {JSON.stringify(verificationReport.rollback.restored_content, null, 2)}
                </pre>
              </div>

              {verificationReport.metric_series.length > 0 && (
                <div className="rounded border border-amber-200 bg-white p-3">
                  <p className="text-xs font-semibold text-slate-900">
                    {verificationReport.metric_label} Across Versions (Before / Applied /
                    Rolled Back)
                  </p>
                  <div className="mt-2 h-44 w-full" aria-label="Rollback metric chart">
                    <ResponsiveContainer width="100%" height="100%">
                      <LineChart data={verificationReport.metric_series}>
                        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                        <XAxis dataKey="label" fontSize={11} />
                        <YAxis fontSize={11} />
                        <Tooltip />
                        {verificationReport.metric_series.map((pt) => (
                          <ReferenceLine
                            key={`${pt.label}-v${pt.config_version}`}
                            x={pt.label}
                            stroke="#64748b"
                            strokeDasharray="3 3"
                            label={{
                              value: `v${pt.config_version}`,
                              position: "top",
                              fontSize: 10,
                            }}
                          />
                        ))}
                        <Line
                          type="monotone"
                          dataKey="value"
                          stroke="#b45309"
                          strokeWidth={2}
                          isAnimationActive={false}
                        />
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {/* Immutable Audit History */}
      <section
        data-testid="audit-history-section"
        aria-labelledby="audit-heading"
        className="rounded-lg border border-slate-200 bg-white p-5 shadow-xs"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 id="audit-heading" className="text-base font-semibold text-slate-900">
              Immutable Audit History
            </h3>
            <p data-testid="immutable-history-note" className="text-xs text-slate-600">
              Audit and configuration history is immutable and cannot be edited or deleted.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Filter audit kind"
              data-testid="audit-kind-filter"
              value={auditFilter}
              onChange={(e) => setAuditFilter(e.target.value as AuditEntryKind | "")}
              className="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-900"
            >
              <option value="">All kinds ({auditEntries.length})</option>
              {AUDIT_KINDS.map((k) => (
                <option key={k} value={k}>
                  {k}
                </option>
              ))}
            </select>
            <button
              type="button"
              data-testid="copy-audit-json-btn"
              onClick={() => void handleCopyAuditJson()}
              className="rounded border border-slate-300 bg-slate-50 px-3 py-1 text-xs font-medium text-slate-800 hover:bg-slate-100"
            >
              {copied ? "Copied JSON" : "Copy as JSON"}
            </button>
          </div>
        </div>

        {filteredAudit.length === 0 ? (
          <p className="mt-3 text-xs text-slate-600">No audit entries match this filter.</p>
        ) : (
          <div className="mt-3 overflow-x-auto rounded border border-slate-200">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 font-semibold text-slate-600">
                <tr>
                  <th className="px-3 py-2">Kind</th>
                  <th className="px-3 py-2">Actor</th>
                  <th className="px-3 py-2">Reason</th>
                  <th className="px-3 py-2">Time (UTC)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {filteredAudit.map((entry) => (
                  <tr key={entry.id}>
                    <td className="px-3 py-2 font-mono font-semibold text-slate-900">
                      {entry.kind}
                    </td>
                    <td className="px-3 py-2 text-slate-700">{entry.actor}</td>
                    <td className="px-3 py-2 text-slate-800">{entry.reason}</td>
                    <td className="px-3 py-2 font-mono text-slate-600">
                      {entry.timestamp}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
