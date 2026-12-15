"""Validated investigation tools confined to incident evidence."""
from typing import Annotated, Literal

from pydantic import Field, model_validator
from typing import Self

from sentinel.incidents import detail
from sentinel.models import Cache, Agent, Retry, Providers, Settings, StrictModel, Id
from sentinel.store import Store
from .retrieval import retrieve


class EmptyArgs(StrictModel):
    pass


class RunbookArgs(StrictModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=3, ge=1, le=5)


class Changes(StrictModel):
    cache: Cache | None = None
    agent: Agent | None = None
    retry: Retry | None = None
    provider: Providers | None = None

    @model_validator(mode="after")
    def nonempty(self) -> Self:
        if not self.model_fields_set or all(getattr(self, x) is None for x in self.model_fields_set):
            raise ValueError("empty changes")
        return self


class ProposalArgs(StrictModel):
    config_version: int = Field(ge=1)
    hypothesis: str = Field(min_length=1, max_length=500)
    evidence_ids: list[Id] = Field(min_length=1, max_length=20)
    changes: Changes
    expected_improvement: str = Field(min_length=1, max_length=500)
    risks: str = Field(min_length=1, max_length=500)
    assumptions: str = Field(min_length=1, max_length=500)
    replay_criteria: str = Field(min_length=1, max_length=500)


SCHEMAS = {"query_metrics": EmptyArgs, "get_traces": EmptyArgs,
           "search_runbooks": RunbookArgs, "propose_config_change": ProposalArgs}


def call(store: Store, app_id: str, incident_id: str, name: str, arguments: dict) -> dict:
    if name not in SCHEMAS:
        raise ValueError("invalid_tool")
    args = SCHEMAS[name].model_validate(arguments)
    incident = detail(store, app_id, incident_id)
    if incident is None:
        raise ValueError("unknown_incident")
    evidence = incident["event_ids"]
    if name == "query_metrics":
        result = {key: incident[key] for key in ("category", "baseline", "observed", "thresholds")}
        result["active_config"] = store.active(app_id).model_dump()
        return result
    if name == "get_traces":
        with store.connect() as db:
            rows = db.execute("""SELECT t.payload FROM telemetry t JOIN incident_evidence e
                ON e.app_id=t.app_id AND e.event_id=t.event_id
                WHERE e.app_id=? AND e.incident_id=? ORDER BY t.timestamp DESC,t.event_id DESC LIMIT 20""",
                              (app_id, incident_id)).fetchall()
        from sentinel.models import Event
        allowed = {"event_id", "request_id", "timestamp", "config_version", "latency_ms",
                   "tokens_in", "tokens_out", "iterations", "cache_hit", "provider",
                   "model", "status", "error_category", "task_completed"}
        return {"traces": [Event.model_validate_json(row[0]).model_dump(include=allowed) for row in rows]}
    if name == "search_runbooks":
        return {"passages": retrieve(args.query, args.limit)}
    if not set(args.evidence_ids) <= set(evidence):
        raise ValueError("invalid_evidence")
    active = store.active(app_id)
    if active.version != args.config_version:
        raise ValueError("stale_config")
    settings = active.model_dump(include=set(Settings.model_fields))
    settings.update(args.changes.model_dump(exclude_unset=True, exclude_none=True))
    candidate = Settings.model_validate(settings)
    if candidate.model_dump() == active.model_dump(include=set(Settings.model_fields)):
        raise ValueError("unchanged_config")
    return args.model_dump(exclude_none=True)
