import { useState } from "react";

export interface ExpandableTextProps {
  text: string | null | undefined;
  maxLength?: number;
}

/** Escaped plain-text renderer with truncation and an accessible expand toggle. */
export function ExpandableText({ text, maxLength = 100 }: ExpandableTextProps) {
  const [expanded, setExpanded] = useState(false);

  if (text === null || text === undefined || text === "") {
    return <span className="text-slate-500">unknown</span>;
  }

  if (text.length <= maxLength) {
    return <span>{text}</span>;
  }

  return (
    <span>
      {expanded ? text : `${text.slice(0, maxLength)}...`}{" "}
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        className="text-xs font-medium text-indigo-700 underline hover:text-indigo-900 focus-visible:outline-2 focus-visible:outline-indigo-600"
      >
        {expanded ? "Collapse" : "Expand"}
      </button>
    </span>
  );
}
