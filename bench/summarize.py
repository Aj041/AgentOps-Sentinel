"""Summarize benchmark records into split Markdown tables and JSON.

Strictly separates (provider_label: mock | real) and (split: dev | held_out).
Never blends mock and real data in any aggregate and never uses the word
'achieved' unless an observed value actually meets its gate in that record.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


def _evaluate_record_gates(record: dict[str, Any]) -> tuple[str, list[str]]:
    gates = record.get("policy_gates", [])
    if not gates:
        return "UNKNOWN", ["no_gates_recorded"]
    missed: list[str] = []
    has_unknown = False
    for gate in gates:
        passed = gate.get("passed")
        observed = gate.get("observed")
        name = str(gate.get("name", "unnamed_gate"))
        if observed is None or observed == "unknown" or passed is None:
            has_unknown = True
            missed.append(f"{name}(unknown)")
        elif not passed:
            missed.append(f"{name}(missed)")
    if missed:
        return ("UNKNOWN" if has_unknown and all("(unknown)" in m for m in missed) else "MISSED_GATE"), missed
    return "MEETS_GATE", []


def summarize_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Group records by (provider_label, split) without blending mock and real."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        provider = str(rec.get("provider_label") or rec.get("data_source") or "unknown").lower()
        split = str(rec.get("split") or "unknown").lower()
        gate_status, missed_list = _evaluate_record_gates(rec)
        groups[(provider, split)].append(
            {
                "case": rec.get("case", "unknown"),
                "seed": rec.get("seed"),
                "provider_label": provider,
                "split": split,
                "final_incident_status": rec.get("final_incident_status", "UNKNOWN"),
                "gate_status": gate_status,
                "missed_gates": missed_list,
                "policy_gates": rec.get("policy_gates", []),
                "thresholds_sha256": rec.get("thresholds_sha256", "unknown"),
            }
        )

    ordered_groups: dict[str, list[dict[str, Any]]] = {}
    for provider, split in sorted(groups.keys()):
        ordered_groups[f"{provider}:{split}"] = groups[(provider, split)]
    return {"groups": ordered_groups, "total_records": len(records)}


def render_markdown(summary: dict[str, Any]) -> str:
    """Render split Markdown tables showing target vs observed side by side."""
    lines: list[str] = ["# AgentOps Sentinel Benchmark Summary", ""]
    groups: dict[str, list[dict[str, Any]]] = summary["groups"]
    if not groups:
        lines.append("No benchmark records found.")
        return "\n".join(lines)

    for group_key, rows in groups.items():
        provider, split = group_key.split(":", 1)
        lines.append(f"## Provider: `{provider.upper()}` | Split: `{split.upper()}`")
        lines.append("")
        lines.append("| Case | Seed | Final Status | Gate Details (target vs observed) | Gate Result |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in rows:
            gate_parts = [
                f"{g.get('name')}: target={g.get('target')}, observed={g.get('observed', 'unknown')}"
                for g in row["policy_gates"]
            ]
            gate_str = "; ".join(gate_parts) if gate_parts else "none"
            result_label = (
                "MEETS_GATE"
                if row["gate_status"] == "MEETS_GATE"
                else f"{row['gate_status']} ({', '.join(row['missed_gates'])})"
            )
            lines.append(
                f"| `{row['case']}` | `{row['seed']}` | `{row['final_incident_status']}` "
                f"| {gate_str} | **{result_label}** |"
            )
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Summarize AgentOps Sentinel benchmark records."
    )
    parser.add_argument(
        "paths",
        nargs="+",
        help="JSON record files or directories containing benchmark JSON records.",
    )
    parser.add_argument("--json", action="store_true", help="Output JSON summary instead of Markdown.")
    args = parser.parse_args(argv)

    records: list[dict[str, Any]] = []
    for raw_path in args.paths:
        p = Path(raw_path)
        if p.is_dir():
            for child in sorted(p.glob("*.json")):
                records.append(json.loads(child.read_text(encoding="utf-8")))
        elif p.is_file():
            records.append(json.loads(p.read_text(encoding="utf-8")))
        else:
            print(f"Path not found: {p}", file=sys.stderr)
            return 1

    summary = summarize_records(records)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(render_markdown(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
