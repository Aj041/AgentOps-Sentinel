"""Groq wire formatting. Runtime validators continue to use original evidence UUIDs."""
from .tools import SCHEMAS


def evidence_aliases(evidence: list[str]) -> dict[str, str]:
    return {f"e{index}": value for index, value in enumerate(evidence, 1)}


def resolve_evidence(arguments: dict, aliases: dict[str, str]) -> dict:
    ids = arguments.get("evidence_ids")
    if not isinstance(ids, list) or any(not isinstance(value, str) or value not in aliases for value in ids):
        raise ValueError("invalid_evidence")
    return {**arguments, "evidence_ids": [aliases[value] for value in ids]}


def compact_definitions() -> list[dict]:
    def strip(value):
        if isinstance(value, list):
            return [strip(item) for item in value]
        if isinstance(value, dict):
            return {key: strip(item) for key, item in value.items()
                    if key != "title"}
        return value

    descriptions = {
        "query_metrics": "Read incident baseline, observations and thresholds. Arguments: {}.",
        "get_traces": "Read representative incident traces. Arguments: {}.",
        "search_runbooks": "Search operational runbooks with query and optional limit.",
        "propose_config_change": "Validate a change against the active version. Cite listed evidence aliases, supply every required field and complete changed settings sections. Never apply it.",
    }
    definitions = []
    for name, model in SCHEMAS.items():
        schema = strip(model.model_json_schema())
        if name == "propose_config_change":
            schema["properties"]["evidence_ids"]["items"] = {"type": "string", "pattern": "^e[1-9][0-9]{0,2}$"}
        definitions.append({"type": "function", "function": {
            "name": name, "description": descriptions[name], "parameters": schema}})
    return definitions


def _metrics(values: dict) -> dict:
    return {key: value for key, value in values.items()
            if key not in {"category", "decision", "config_version", "event_ids", "request_ids"}}


def context_for(incident: dict, active: dict, aliases: dict) -> dict:
    return {"category": incident["category"], "affected_config_version": incident["config_version"],
            "event_ids": list(aliases),
            "active_config": {key: value for key, value in active.items()
                              if key not in {"parent_version", "applied_by"}}}


def final_context(context: dict, proposal: dict, tool_results: dict, aliases: dict) -> dict:
    reverse = {value: key for key, value in aliases.items()}
    return {"category": context["category"], "event_ids": context["event_ids"],
            "validated_proposal": {**proposal, "evidence_ids": [reverse[value] for value in proposal["evidence_ids"]]},
            "tool_evidence": tool_results}


def compact_result(name: str, result: dict, aliases: dict[str, str]) -> dict:
    reverse = {value: key for key, value in aliases.items()}
    if name == "query_metrics":
        return {"baseline": _metrics(result["baseline"]),
                "observed": _metrics(result["observed"]),
                "thresholds": _metrics(result["thresholds"])}
    if name == "get_traces":
        traces = [trace for trace in result["traces"] if trace["event_id"] in reverse]
        # Represent distinct observed behaviors, favoring slower and failed requests.
        traces.sort(key=lambda trace: (trace["status"] != "ok", trace["latency_ms"],
                                       trace["iterations"], trace["tokens_in"] + trace["tokens_out"]),
                    reverse=True)
        representatives = []
        seen = set()
        for trace in traces:
            row = {key: trace[key] for key in ("config_version", "latency_ms", "tokens_in",
                   "tokens_out", "iterations", "cache_hit", "provider", "model", "status",
                   "error_category", "task_completed")}
            signature = tuple(row.values())
            if signature in seen:
                continue
            seen.add(signature)
            representatives.append({"id": reverse[trace["event_id"]], **row})
            if len(representatives) == 3:
                break
        return {"sampled": len(traces), "incident_evidence_count": len(aliases),
                "representatives": representatives}
    if name == "propose_config_change":
        return {"validated": True, "config_version": result["config_version"],
                "evidence_ids": [reverse[value] for value in result["evidence_ids"]]}
    return result
