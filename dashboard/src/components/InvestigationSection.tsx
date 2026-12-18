import { useState } from "react";
import type { ActiveConfig, InvestigationReport } from "../api/types";
import { applyConfigDelta, computeConfigDiff } from "../utils/configDiff";
import { ExpandableText } from "./ExpandableText";

export interface InvestigationSectionProps {
  report: InvestigationReport | null;
  activeConfig: ActiveConfig | null;
}

const MAX_LLM_CALLS = 3;

function formatJsonLeaf(val: unknown): string {
  if (val === undefined) return "—";
  if (val === null) return "null";
  if (typeof val === "object") return JSON.stringify(val);
  return String(val);
}

/** Vertical investigation timeline, proposal card, and side-by-side config diff (read-only). */
export function InvestigationSection({
  report,
  activeConfig,
}: InvestigationSectionProps) {
  const [showUnchanged, setShowUnchanged] = useState(false);

  if (!report) {
    return (
      <div
        data-testid="investigation-empty"
        className="mt-6 rounded-lg border border-dashed border-slate-300 bg-white p-5 text-sm text-slate-600"
      >
        No investigation report available for this incident yet.
      </div>
    );
  }

  const llmBadge = report.provider === "mock" ? "MOCK" : "REAL";
  const llmCallsFromEvents = report.events.filter(
    (e) => e["type"] === "llm_call" || e["kind"] === "llm_call"
  ).length;
  const llmCallsUsed = Math.min(
    MAX_LLM_CALLS,
    llmCallsFromEvents > 0 ? llmCallsFromEvents : Math.max(1, Math.min(MAX_LLM_CALLS, report.tool_history.length))
  );

  const tokensKnown =
    report.input_tokens !== null && report.output_tokens !== null;
  const totalTokens = tokensKnown
    ? (report.input_tokens ?? 0) + (report.output_tokens ?? 0)
    : null;

  const proposal = report.proposal;
  const activeObj = (activeConfig ?? {}) as unknown as Record<string, unknown>;
  const proposedObj = proposal
    ? applyConfigDelta(activeObj, proposal.changes)
    : activeObj;
  const diffRows = proposal ? computeConfigDiff(activeObj, proposedObj) : [];
  const changedRows = diffRows.filter((r) => r.kind !== "unchanged");
  const unchangedRows = diffRows.filter((r) => r.kind === "unchanged");

  return (
    <div className="mt-6 space-y-6" data-testid="investigation-section">
      {/* Investigation Timeline */}
      <div className="rounded-lg border border-slate-200 bg-white p-5 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-base font-semibold text-slate-900">
            Investigation Timeline
          </h3>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span
              data-testid="llm-calls-counter"
              className="rounded border border-slate-300 bg-slate-100 px-2.5 py-0.5 font-medium text-slate-800"
            >
              LLM calls used: {llmCallsUsed} of {MAX_LLM_CALLS}
            </span>
            <span
              data-testid="llm-tokens-counter"
              className="rounded border border-slate-300 bg-slate-100 px-2.5 py-0.5 font-medium text-slate-800"
            >
              Tokens: {totalTokens !== null ? totalTokens : "unknown"}
            </span>
            <span
              data-testid="investigator-provider-badge"
              className={`rounded-full border px-2.5 py-0.5 font-semibold ${
                llmBadge === "MOCK"
                  ? "border-sky-400 bg-sky-100 text-sky-950"
                  : "border-emerald-400 bg-emerald-100 text-emerald-950"
              }`}
            >
              LLM: {llmBadge} ({report.model})
            </span>
          </div>
        </div>

        <ol className="mt-4 space-y-3 border-l-2 border-slate-200 pl-4">
          <li id="step-llm-start" className="text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true">🤖</span>
              <span className="font-semibold text-slate-900">llm_call</span>
              <span className="rounded bg-slate-100 px-1.5 py-0.5 font-semibold text-slate-800">
                {llmBadge}
              </span>
              <span className="text-slate-600">
                Duration: {report.duration_ms !== null ? `${report.duration_ms} ms` : "unknown"}
              </span>
              <span className="text-slate-600">
                Tokens:{" "}
                {tokensKnown
                  ? `${report.input_tokens} in / ${report.output_tokens} out`
                  : "unknown"}
              </span>
            </div>
            <p className="mt-1 text-slate-700">
              Status: {report.status} · Started: {report.started_at}
            </p>
          </li>

          {report.tool_history.map((step, idx) => (
            <li key={`${step.tool}-${idx}`} id={`step-tool-${idx}`} className="text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span aria-hidden="true">🔧</span>
                <span className="font-semibold text-slate-900">tool_call</span>
                <span className="font-mono text-indigo-800">{step.tool}</span>
                <span className="text-slate-600">Duration: {step.duration_ms} ms</span>
              </div>
            </li>
          ))}

          <li id="step-validation" className="text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true">🛡</span>
              <span className="font-semibold text-slate-900">validation</span>
              <span
                data-testid="validation-outcome"
                className="text-slate-700"
              >
                {proposal?.validation_outcome ?? "not available yet"}
              </span>
            </div>
          </li>
        </ol>
      </div>

      {/* Proposal Card + Side-by-Side Config Diff */}
      {proposal && (
        <div
          data-testid="proposal-card"
          className="rounded-lg border border-slate-200 bg-white p-5 shadow-xs"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-base font-semibold text-slate-900">
              Proposed Remediation (Config v{proposal.config_version})
            </h3>
            <span className="rounded bg-amber-100 px-2.5 py-0.5 text-xs font-semibold text-amber-950">
              Not Applied
            </span>
          </div>

          <dl className="mt-4 grid gap-3 text-sm sm:grid-cols-2">
            <div>
              <dt className="text-xs font-medium text-slate-600">Root Cause / Hypothesis</dt>
              <dd className="mt-0.5 text-slate-900" data-testid="proposal-root-cause">
                <ExpandableText text={proposal.hypothesis} maxLength={120} />
              </dd>
            </div>
            <div>
              <dt className="text-xs font-medium text-slate-600">Expected Effect</dt>
              <dd className="mt-0.5 text-slate-900" data-testid="proposal-expected-effect">
                <ExpandableText text={proposal.expected_improvement} maxLength={120} />
              </dd>
            </div>
            <div>
              <dt className="text-xs font-medium text-slate-600">Risks</dt>
              <dd className="mt-0.5 text-slate-800">
                <ExpandableText text={proposal.risks} maxLength={120} />
              </dd>
            </div>
            <div>
              <dt className="text-xs font-medium text-slate-600">Assumptions &amp; Replay Criteria</dt>
              <dd className="mt-0.5 text-slate-800">
                <ExpandableText
                  text={
                    proposal.assumptions || proposal.replay_criteria
                      ? `${proposal.assumptions ?? ""} ${proposal.replay_criteria ?? ""}`.trim()
                      : null
                  }
                  maxLength={120}
                />
              </dd>
            </div>
          </dl>

          {/* Evidence Links */}
          <div className="mt-4">
            <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-600">
              Cited Evidence
            </h4>
            {proposal.evidence_ids.length === 0 ? (
              <p className="mt-1 text-xs text-slate-600">No evidence IDs cited.</p>
            ) : (
              <ul className="mt-1 space-y-1 text-xs">
                {proposal.evidence_ids.map((evId, idx) => (
                  <li key={evId} className="flex items-center gap-2 font-mono text-slate-800">
                    <span>{evId}</span>
                    <a
                      href={
                        report.tool_history[idx]
                          ? `#step-tool-${idx}`
                          : "#step-llm-start"
                      }
                      className="font-sans text-indigo-700 underline hover:text-indigo-900"
                    >
                      View timeline step
                    </a>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {/* Side-by-Side Config Diff */}
          <div className="mt-5" data-testid="config-diff-table">
            <div className="flex items-center justify-between">
              <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-600">
                Config Diff ({changedRows.length} changed, {unchangedRows.length} unchanged)
              </h4>
              {unchangedRows.length > 0 && (
                <button
                  type="button"
                  onClick={() => setShowUnchanged((prev) => !prev)}
                  className="text-xs font-medium text-indigo-700 underline hover:text-indigo-900"
                >
                  {showUnchanged ? "Hide unchanged keys" : "Show unchanged keys"}
                </button>
              )}
            </div>

            <div className="mt-2 overflow-x-auto rounded border border-slate-200">
              <table className="min-w-full divide-y divide-slate-200 text-left font-mono text-xs">
                <thead className="bg-slate-50 font-sans text-slate-600">
                  <tr>
                    <th className="px-3 py-2">Key</th>
                    <th className="px-3 py-2">Active</th>
                    <th className="px-3 py-2">Proposed</th>
                    <th className="px-3 py-2">Change</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {(showUnchanged ? diffRows : changedRows).map((row) => (
                    <tr
                      key={row.path}
                      className={
                        row.kind === "changed"
                          ? "bg-amber-50"
                          : row.kind === "added"
                            ? "bg-emerald-50"
                            : row.kind === "removed"
                              ? "bg-rose-50"
                              : "bg-white text-slate-500"
                      }
                    >
                      <td className="px-3 py-1.5 font-semibold text-slate-900">
                        {row.path}
                      </td>
                      <td className="px-3 py-1.5 text-slate-700">
                        {formatJsonLeaf(row.before)}
                      </td>
                      <td className="px-3 py-1.5 font-semibold text-slate-900">
                        {formatJsonLeaf(row.after)}
                      </td>
                      <td className="px-3 py-1.5 font-sans uppercase text-[10px]">
                        {row.kind}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <p
            data-testid="proposal-not-applied-note"
            className="mt-4 rounded border border-amber-300 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-950"
          >
            Proposed, not applied. Nothing changes until replay passes and a human approves.
          </p>
        </div>
      )}
    </div>
  );
}
