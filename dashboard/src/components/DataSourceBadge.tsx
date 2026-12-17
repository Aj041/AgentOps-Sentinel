import type { DataSourceKind } from "../api/types";

export interface DataSourceBadgeProps {
  source: DataSourceKind;
}

const BADGE_STYLES: Record<DataSourceKind, string> = {
  FIXTURE: "border-amber-400 bg-amber-100 text-amber-950",
  MOCK: "border-sky-400 bg-sky-100 text-sky-950",
  REAL: "border-emerald-400 bg-emerald-100 text-emerald-950",
};

/** Permanent top-bar badge identifying FIXTURE, MOCK, or REAL data provenance. */
export function DataSourceBadge({ source }: DataSourceBadgeProps) {
  return (
    <span
      data-testid="data-source-badge"
      className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-semibold tracking-wide ${BADGE_STYLES[source]}`}
    >
      <span className="text-[10px] uppercase opacity-80">DATA SOURCE:</span>
      <span>{source}</span>
    </span>
  );
}
