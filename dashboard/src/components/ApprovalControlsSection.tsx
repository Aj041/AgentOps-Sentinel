import { useRef, useState } from "react";
import {
  applyApprovedIncident,
  submitIncidentApproval,
  type ApiActionResult,
  type ApprovalPayload,
} from "../api/client";
import type {
  ActiveConfig,
  DataSourceKind,
  Incident,
  IncidentState,
  InvestigationReport,
  ReplayReport,
} from "../api/types";
import { applyConfigDelta, computeConfigDiff } from "../utils/configDiff";
import { DataSourceBadge } from "./DataSourceBadge";

export interface ApprovalControlsSectionProps {
  incident: Incident;
  investigationReport: InvestigationReport | null;
  replayReport: ReplayReport | null;
  activeConfig: ActiveConfig | null;
  dataSource: DataSourceKind;
  pollIntervalSeconds?: number;
  onSubmitApproval?: (
    appId: string,
    incidentId: string,
    payload: ApprovalPayload
  ) => Promise<ApiActionResult>;
  onApplyApproved?: (
    appId: string,
    incidentId: string
  ) => Promise<ApiActionResult>;
}

const NON_APPROVABLE_REASONS: Record<Exclude<IncidentState, "AWAITING_APPROVAL">, string> = {
  DETECTED: "Approval is unavailable: incident has not been investigated or replayed yet.",
  INVESTIGATING: "Approval is unavailable: investigation is still running.",
  PROPOSED: "Approval is unavailable: isolated replay verification has not completed yet.",
  REPLAYED: "Approval is unavailable: waiting for replay gate promotion.",
  REJECTED: "REJECTED incidents failed replay verification and can never be applied.",
  APPLIED: "Change is already applied and awaiting live verification.",
  VERIFYING: "Live verification is already running on the applied configuration.",
  RESOLVED: "Incident is already resolved; no further approval actions are allowed.",
  ROLLED_BACK: "Incident was automatically rolled back; no further approval actions are allowed.",
  REVIEW_REQUIRED: "Operator review is required before this incident can proceed.",
};

/**
 * Two-step human approval & apply controls.
 *
 * Strictly absent from the DOM unless incident.state === "AWAITING_APPROVAL".
 * Never auto-approves, never binds keyboard shortcuts, never uses localStorage.
 */
export function ApprovalControlsSection({
  incident,
  investigationReport,
  replayReport,
  activeConfig,
  dataSource,
  pollIntervalSeconds = 5,
  onSubmitApproval = submitIncidentApproval,
  onApplyApproved = applyApprovedIncident,
}: ApprovalControlsSectionProps) {
  const [reviewed, setReviewed] = useState(false);
  const [actor, setActor] = useState("operator");
  const [comment, setComment] = useState("");
  const [confirmMode, setConfirmMode] = useState<"none" | "approve" | "apply">("none");
  const [confirmInput, setConfirmInput] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [approvedPendingApply, setApprovedPendingApply] = useState(false);
  const [appliedVersion, setAppliedVersion] = useState<number | null>(null);
  const [rejectedDone, setRejectedDone] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  // Synchronous ref guard prevents rapid double-click double-submits.
  const inFlightRef = useRef(false);

  if (incident.state !== "AWAITING_APPROVAL") {
    const reason =
      NON_APPROVABLE_REASONS[
        incident.state as Exclude<IncidentState, "AWAITING_APPROVAL">
      ] ?? "Approval controls are not available for this incident state.";
    return (
      <section
        data-testid="approval-unavailable"
        className="mt-6 rounded-lg border border-slate-200 bg-slate-50 p-4 text-xs text-slate-700"
      >
        <p className="font-semibold text-slate-800">Human Approval</p>
        <p className="mt-1">{reason}</p>
      </section>
    );
  }

  const proposal = investigationReport?.proposal ?? null;
  const activeObj = (activeConfig ?? {}) as unknown as Record<string, unknown>;
  const proposedObj = proposal
    ? applyConfigDelta(activeObj, proposal.changes)
    : activeObj;
  const changedRows = proposal
    ? computeConfigDiff(activeObj, proposedObj).filter((r) => r.kind !== "unchanged")
    : [];

  const expectedActiveVersion = activeConfig?.version ?? incident.config_version ?? 1;
  const proposalId = investigationReport?.investigation_id ?? "";
  const replayId = replayReport?.replay_id ?? "";
  const canBind = Boolean(proposalId && replayId);

  const passedChecks = replayReport?.checks.filter((c) => c.passed).length ?? 0;
  const totalChecks = replayReport?.checks.length ?? 0;

  const confirmMatches =
    confirmInput.trim() === incident.category ||
    confirmInput.trim() === incident.incident_id;

  async function handleDecision(decision: "approve" | "reject") {
    if (inFlightRef.current || submitting || !canBind) return;
    inFlightRef.current = true;
    setSubmitting(true);
    setErrorMessage(null);
    try {
      const result = await onSubmitApproval(
        incident.app_id,
        incident.incident_id,
        {
          decision,
          actor: actor.trim() || "operator",
          comment: comment.trim(),
          proposal_id: proposalId,
          replay_report_id: replayId,
          expected_active_version: expectedActiveVersion,
        }
      );
      if (result.status === 409) {
        setErrorMessage(
          "This changed since you opened it; reload and review again"
        );
        return;
      }
      if (result.status < 200 || result.status >= 300) {
        setErrorMessage(
          `Approval request failed (HTTP ${result.status}): ${String(result.body.detail ?? "error")}`
        );
        return;
      }
      if (decision === "approve") {
        setApprovedPendingApply(true);
        setConfirmMode("none");
        setConfirmInput("");
      } else {
        setRejectedDone(true);
        setConfirmMode("none");
      }
    } catch (err) {
      setErrorMessage(
        err instanceof Error
          ? `Request failed (not retried automatically): ${err.message}`
          : "Request failed (not retried automatically)"
      );
    } finally {
      inFlightRef.current = false;
      setSubmitting(false);
    }
  }

  async function handleApply() {
    if (inFlightRef.current || submitting) return;
    inFlightRef.current = true;
    setSubmitting(true);
    setErrorMessage(null);
    try {
      const result = await onApplyApproved(
        incident.app_id,
        incident.incident_id
      );
      if (result.status === 409) {
        setErrorMessage(
          "This changed since you opened it; reload and review again"
        );
        return;
      }
      if (result.status < 200 || result.status >= 300) {
        setErrorMessage(
          `Apply failed (HTTP ${result.status}): ${String(result.body.detail ?? "error")}`
        );
        return;
      }
      const nextVer =
        typeof result.body.applied_version === "number"
          ? result.body.applied_version
          : expectedActiveVersion + 1;
      setAppliedVersion(nextVer);
      setApprovedPendingApply(false);
      setConfirmMode("none");
    } catch (err) {
      setErrorMessage(
        err instanceof Error
          ? `Apply failed (not retried automatically): ${err.message}`
          : "Apply failed (not retried automatically)"
      );
    } finally {
      inFlightRef.current = false;
      setSubmitting(false);
    }
  }

  return (
    <section
      data-testid="approval-controls-section"
      aria-labelledby="approval-heading"
      className="mt-6 space-y-4 rounded-lg border-2 border-indigo-200 bg-white p-5 shadow-xs"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id="approval-heading" className="text-base font-semibold text-slate-900">
          Human Approval &amp; Two-Step Apply
        </h3>
        <DataSourceBadge source={dataSource} />
      </div>

      {/* Review Summary Panel */}
      <div className="rounded-md border border-slate-200 bg-slate-50 p-4 text-xs text-slate-800">
        <p className="font-semibold text-slate-900">Review Before Decision</p>
        <ul className="mt-2 space-y-1">
          <li>
            <strong>Binding active config version:</strong> v{expectedActiveVersion}
          </li>
          <li>
            <strong>Replay verdict:</strong>{" "}
            {replayReport
              ? `${replayReport.verdict} (${passedChecks}/${totalChecks} checks passed)`
              : "unknown"}
          </li>
          <li>
            <strong>Proposed changes:</strong>{" "}
            {changedRows.length > 0
              ? changedRows
                  .map(
                    (r) =>
                      `${r.path}: ${JSON.stringify(r.before)} -> ${JSON.stringify(r.after)}`
                  )
                  .join("; ")
              : "none"}
          </li>
        </ul>
      </div>

      {errorMessage && (
        <div
          role="alert"
          data-testid="approval-error"
          className="rounded-md border border-rose-300 bg-rose-50 p-3 text-xs font-medium text-rose-950"
        >
          {errorMessage}
        </div>
      )}

      {appliedVersion !== null && (
        <div
          role="status"
          data-testid="apply-success-banner"
          className="rounded-md border border-emerald-300 bg-emerald-50 p-3 text-xs font-medium text-emerald-950"
        >
          Approved change applied as config version <strong>v{appliedVersion}</strong>.
          Target app will adopt it within ~{pollIntervalSeconds}s and live verification
          is now running.
        </div>
      )}

      {rejectedDone && (
        <div
          role="status"
          data-testid="reject-success-banner"
          className="rounded-md border border-slate-300 bg-slate-100 p-3 text-xs font-medium text-slate-900"
        >
          Proposal rejected. No configuration change was applied.
        </div>
      )}

      {/* Step 1: Approve / Reject */}
      {!approvedPendingApply && appliedVersion === null && !rejectedDone && (
        <div className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block text-xs font-medium text-slate-700">
              Operator Name
              <input
                type="text"
                value={actor}
                onChange={(e) => setActor(e.target.value)}
                className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900"
              />
            </label>
            <label className="block text-xs font-medium text-slate-700">
              Comment (optional)
              <input
                type="text"
                value={comment}
                onChange={(e) => setComment(e.target.value)}
                placeholder="Reason for approval or rejection"
                className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900"
              />
            </label>
          </div>

          <label className="flex items-center gap-2 text-xs font-medium text-slate-900">
            <input
              type="checkbox"
              data-testid="review-checkbox"
              checked={reviewed}
              onChange={(e) => setReviewed(e.target.checked)}
              className="h-4 w-4 rounded border-slate-300"
            />
            I reviewed the replay report and the config diff
          </label>

          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              data-testid="open-approve-dialog-btn"
              disabled={!reviewed || submitting || !canBind}
              onClick={() => {
                setConfirmInput("");
                setConfirmMode("approve");
              }}
              className="rounded-md bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              Approve
            </button>
            <button
              type="button"
              data-testid="reject-btn"
              disabled={submitting || !canBind}
              onClick={() => void handleDecision("reject")}
              className="rounded-md border border-rose-400 bg-rose-50 px-4 py-2 text-xs font-semibold text-rose-900 hover:bg-rose-100 disabled:cursor-not-allowed disabled:opacity-50"
            >
              Reject
            </button>
          </div>
        </div>
      )}

      {/* Confirmation Dialog for Step 1 (Approve) */}
      {confirmMode === "approve" && (
        <div
          role="dialog"
          aria-modal="true"
          data-testid="approve-confirm-dialog"
          className="rounded-md border-2 border-indigo-400 bg-indigo-50 p-4 text-xs text-slate-900"
        >
          <p className="font-semibold">Confirm Approval</p>
          <p className="mt-1">
            After apply, this configuration goes live for the target app within ~
            {pollIntervalSeconds}s (one poll interval).
          </p>
          <p className="mt-1 font-mono text-[11px]">
            Changes:{" "}
            {changedRows.map((r) => `${r.path}=${JSON.stringify(r.after)}`).join(", ") ||
              "none"}
          </p>
          <label className="mt-3 block font-medium">
            Type <code>{incident.category}</code> or <code>{incident.incident_id}</code>{" "}
            to confirm:
            <input
              type="text"
              data-testid="confirm-type-input"
              value={confirmInput}
              onChange={(e) => setConfirmInput(e.target.value)}
              className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
            />
          </label>
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              data-testid="confirm-approve-submit-btn"
              disabled={!confirmMatches || submitting}
              onClick={() => void handleDecision("approve")}
              className="rounded bg-indigo-700 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
            >
              {submitting ? "Submitting..." : "Confirm Approval"}
            </button>
            <button
              type="button"
              onClick={() => setConfirmMode("none")}
              className="rounded border border-slate-300 bg-white px-3 py-1.5 text-xs"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {/* Step 2: Explicit Apply Approved Change */}
      {approvedPendingApply && appliedVersion === null && (
        <div
          data-testid="apply-step-panel"
          className="rounded-md border border-emerald-300 bg-emerald-50 p-4 text-xs text-emerald-950"
        >
          <p className="font-semibold">
            Step 1 recorded: Approval saved for config v{expectedActiveVersion}.
          </p>
          <p className="mt-1">
            Nothing has been applied yet. Click below to execute Step 2 and publish the
            new configuration version.
          </p>
          {confirmMode !== "apply" ? (
            <button
              type="button"
              data-testid="open-apply-confirm-btn"
              disabled={submitting}
              onClick={() => setConfirmMode("apply")}
              className="mt-3 rounded bg-emerald-700 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-800 disabled:opacity-50"
            >
              Apply approved change
            </button>
          ) : (
            <div className="mt-3 flex items-center gap-2">
              <button
                type="button"
                data-testid="confirm-apply-submit-btn"
                disabled={submitting}
                onClick={() => void handleApply()}
                className="rounded bg-emerald-800 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
              >
                {submitting ? "Applying..." : "Confirm Apply Now"}
              </button>
              <button
                type="button"
                onClick={() => setConfirmMode("none")}
                className="rounded border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-800"
              >
                Cancel
              </button>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
