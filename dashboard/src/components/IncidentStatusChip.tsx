import type { IncidentState } from "../api/types";

export interface IncidentStatusChipProps {
  state: IncidentState;
}

const STATE_STYLES: Record<IncidentState, { classes: string; symbol: string }> = {
  DETECTED: {
    classes: "border-slate-400 bg-slate-100 text-slate-900",
    symbol: "●",
  },
  INVESTIGATING: {
    classes: "border-sky-500 bg-sky-100 text-sky-950",
    symbol: "◐",
  },
  PROPOSED: {
    classes: "border-indigo-500 bg-indigo-100 text-indigo-950",
    symbol: "◈",
  },
  REPLAYED: {
    classes: "border-violet-500 bg-violet-100 text-violet-950",
    symbol: "◆",
  },
  AWAITING_APPROVAL: {
    classes: "border-yellow-600 bg-yellow-100 text-yellow-950",
    symbol: "⏸",
  },
  APPLIED: {
    classes: "border-cyan-600 bg-cyan-100 text-cyan-950",
    symbol: "▶",
  },
  VERIFYING: {
    classes: "border-blue-600 bg-blue-100 text-blue-950",
    symbol: "◎",
  },
  // Terminal statuses use distinct symbols, borders, and patterns (colour-blind-safe).
  RESOLVED: {
    classes: "border-2 border-emerald-700 bg-emerald-100 text-emerald-950",
    symbol: "✓",
  },
  REJECTED: {
    classes: "border-2 border-dashed border-rose-700 bg-rose-100 text-rose-950",
    symbol: "✕",
  },
  ROLLED_BACK: {
    classes: "border-2 border-dotted border-amber-700 bg-amber-100 text-amber-950",
    symbol: "↺",
  },
  REVIEW_REQUIRED: {
    classes: "border-2 border-orange-700 bg-orange-100 text-orange-950",
    symbol: "⚠",
  },
};

/** Colour-blind-safe incident status badge combining symbol, border style, and text. */
export function IncidentStatusChip({ state }: IncidentStatusChipProps) {
  const meta = STATE_STYLES[state] ?? STATE_STYLES.DETECTED;
  return (
    <span
      data-testid={`status-chip-${state}`}
      className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-semibold ${meta.classes}`}
    >
      <span aria-hidden="true">{meta.symbol}</span>
      <span>{state}</span>
    </span>
  );
}
