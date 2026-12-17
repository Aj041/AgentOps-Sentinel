/** Typed response contracts matching docs/API_CONTRACTS.md (v1). */

export type DataSourceKind = "FIXTURE" | "MOCK" | "REAL";

export interface AppSummary {
  app_id: string;
  name: string;
}

export interface ActiveConfig {
  version: number;
  parent_version: number | null;
  cache: {
    enabled: boolean;
    mode: "exact";
    ttl_s: number;
  };
  agent: {
    max_iterations: number;
    token_budget: number;
  };
  retry: {
    max_attempts: number;
    backoff_ms: number;
  };
  provider: {
    primary: "mock" | "openai" | "anthropic";
    fallback: "mock" | "openai" | "anthropic" | null;
  };
  applied_by: "bootstrap" | "operator" | "rollback";
}

export interface TelemetryEvent {
  event_id: string;
  app_id: string;
  request_id: string;
  timestamp: string;
  config_version: number;
  latency_ms: number;
  tokens_in: number | null;
  tokens_out: number | null;
  iterations: number;
  cache_hit: boolean;
  provider: "mock" | "openai" | "anthropic";
  model: string;
  status: "ok" | "error";
  error_category:
    | "timeout"
    | "rate_limit"
    | "provider_error"
    | "invalid_output"
    | "internal"
    | null;
  prompt_hash: string;
  task_completed: boolean;
  estimated_cost: number | null;
  pricing_assumptions: {
    input_usd_per_million: number;
    output_usd_per_million: number;
  } | null;
  replay_case_id: string | null;
}

export interface Incident {
  app_id: string;
  incident_id: string;
  category: "latency" | "runaway" | "rate_limit";
  context: string;
  severity: "warning";
  state: string;
  detected_at: string;
  last_occurrence_at: string;
  config_version: number;
  baseline: Record<string, unknown>;
  observed: Record<string, unknown>;
  thresholds: Record<string, number>;
  summary: string;
  occurrence_count: number;
  event_ids: string[];
}

export interface MetricsSummary {
  request_count: number;
  completed_tasks: number;
  tokens_in: number;
  tokens_out: number;
  total_tokens: number;
  tokens_per_completed_task: number | null;
  estimated_aggregate_cost: number | null;
  cost_per_completed_task: number | null;
  known_cost_percentage: number;
}

export interface HealthStatus {
  status: string;
}
