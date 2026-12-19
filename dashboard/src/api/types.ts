/** Typed response contracts matching docs/API_CONTRACTS.md (v1). */

export type DataSourceKind = "FIXTURE" | "MOCK" | "REAL";

export type IncidentState =
  | "DETECTED"
  | "INVESTIGATING"
  | "PROPOSED"
  | "REPLAYED"
  | "REJECTED"
  | "AWAITING_APPROVAL"
  | "APPLIED"
  | "VERIFYING"
  | "RESOLVED"
  | "ROLLED_BACK"
  | "REVIEW_REQUIRED";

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
  state: IncidentState;
  detected_at: string;
  last_occurrence_at: string;
  config_version: number | null;
  baseline: Record<string, unknown> | null;
  observed: Record<string, unknown> | null;
  thresholds: Record<string, number> | null;
  summary: string;
  occurrence_count: number;
  event_ids: string[];
}

export interface IncidentTimelineEntry {
  id: number;
  timestamp: string;
  event_type: string;
  details: Record<string, unknown>;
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

export interface InvestigationProposal {
  config_version: number;
  hypothesis: string | null;
  evidence_ids: string[];
  changes: Record<string, unknown>;
  expected_improvement: string | null;
  risks?: string | null;
  assumptions?: string | null;
  replay_criteria?: string | null;
  validation_outcome?: string | null;
}

export interface InvestigationToolStep {
  tool: string;
  duration_ms: number;
}

export interface InvestigationReport {
  investigation_id: string;
  incident_id: string;
  app_id: string;
  status: string;
  started_at: string;
  completed_at: string | null;
  error: string | null;
  evidence: string[];
  hypotheses: Array<{ explanation: string; evidence_ids: string[] }>;
  tool_history: InvestigationToolStep[];
  proposal: InvestigationProposal | null;
  provider: "mock" | "openai" | "anthropic";
  model: string;
  input_tokens: number | null;
  output_tokens: number | null;
  duration_ms: number | null;
  events: Array<Record<string, unknown>>;
}

export interface ReplayMetricSet {
  p95_latency_ms?: number | null;
  cache_hit_rate?: number | null;
  tokens_per_task?: number | null;
  completion_rate?: number | null;
  success_rate?: number | null;
}

export interface ReplayPolicyCheck {
  name: string;
  rule_description: string;
  observed: number | string | null;
  target: number | string;
  passed: boolean;
  evaluable?: boolean;
}

export interface ReplayReport {
  replay_id: string;
  incident_id: string;
  verdict: "PASSED" | "REJECTED";
  rejection_reason: string | null;
  adapter_name: string;
  adapter_version: string;
  data_source: "MOCK" | "REAL";
  case_count: number;
  min_required_cases: number;
  seed: number | null;
  baseline_metrics: ReplayMetricSet;
  candidate_metrics: ReplayMetricSet;
  checks: ReplayPolicyCheck[];
}

export interface VerificationMetricRow {
  name: string;
  observed: number | string | null;
  target: number | string;
  passed: boolean | null;
}

export interface VerificationSeriesPoint {
  label: string;
  value: number;
  config_version: number;
}

export interface RollbackDetails {
  failed_version: number;
  new_version: number;
  restored_from_version: number;
  restored_content: Record<string, unknown>;
  reason: string;
  rolled_back_at: string;
}

export interface VerificationReport {
  remediation_id: string;
  incident_id: string;
  applied_version: number;
  status: "VERIFYING" | "PASS" | "FAIL" | "INCONCLUSIVE";
  samples_collected: number;
  min_samples: number;
  time_left_seconds: number | null;
  workload_shift_suspected: boolean;
  data_source: "MOCK" | "REAL";
  metric_label: string;
  metrics: VerificationMetricRow[];
  metric_series: VerificationSeriesPoint[];
  rollback: RollbackDetails | null;
}

export type AuditEntryKind =
  | "transition"
  | "approval"
  | "apply"
  | "verification"
  | "rollback";

export interface AuditEntry {
  id: string;
  kind: AuditEntryKind;
  actor: string;
  timestamp: string;
  reason: string;
  details: Record<string, unknown>;
}

export interface SelfMonitoringData {
  detector_loop_last_run: string | null;
  investigation_failures: number | null;
  llm_budget_exhausted_count: number | null;
  stage_timings_ms: Record<string, number | null> | null;
}

export interface SelfMonitoringStatus {
  available: boolean;
  status: string;
  captured_at: string;
  data: SelfMonitoringData | null;
}

export interface UsageByDataSourceRow {
  data_source: string;
  llm_calls: number | null;
  tokens_in: number | null;
  tokens_out: number | null;
  estimated_cost: number | null;
}

export interface UsageSummaryStatus {
  available: boolean;
  status: string;
  captured_at: string;
  by_data_source: UsageByDataSourceRow[];
}

export interface EvidenceBundleResult {
  status: number;
  capturedAt: string | null;
  filename: string | null;
  payload: Record<string, unknown> | null;
  error: string | null;
}
