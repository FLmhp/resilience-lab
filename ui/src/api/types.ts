/** Host API and frozen v1 document shapes used by the dashboard.
 *
 * The browser only reads these values. It never computes a verdict.
 */

export type RunState =
  | "QUEUED"
  | "CONNECTING"
  | "RUNNING"
  | "COLLECTING"
  | "VERIFYING"
  | "COMPLETED"
  | "ABORTED"
  | "ERROR";

export type Verdict = "PASS" | "FAIL" | "INVALID" | "NOT_EVALUATED";
export type DataMode = "live" | "replay";
export type Mode = "protected" | "unprotected";
export type Severity = "INFO" | "WARN" | "ERROR";
export type AssertionStatus = "PASS" | "FAIL" | "INVALID";

export const RUN_STATES: RunState[] = [
  "QUEUED",
  "CONNECTING",
  "RUNNING",
  "COLLECTING",
  "VERIFYING",
  "COMPLETED",
  "ABORTED",
  "ERROR"
];

export const TERMINAL_STATES: Record<string, true> = {
  COMPLETED: true,
  ABORTED: true,
  ERROR: true
};

export interface TargetHealth {
  configured: boolean;
  state: string;
  transport: string;
  last_error: string | null;
  build_id?: string | null;
}

export interface Health {
  host: string;
  version: string;
  data_mode: DataMode | string;
  target: TargetHealth;
  capabilities?: string[];
  scenarios?: number;
  mock?: boolean;
}

export interface AssertionConfig {
  metric: string;
  op: string;
  value: string | number;
}

export interface RunConfig {
  duration_ms: number;
  warmup_ms: number;
  period_us: number;
  deadline_us: number;
  mode: Mode;
  ipc_timeout_us: number;
  max_sample_age_us: number;
}

export interface FaultConfig {
  id: string;
  type: string;
  target: string;
  at_ms: number;
  delay_ms?: number;
  hold_ms?: number;
}

export interface RecoveryConfig {
  restart: boolean;
  max_restarts: number;
  backoff_ms: number;
  stable_cycles: number;
}

export interface ExperimentConfig {
  schema_version: number;
  name: string;
  workload: string;
  seed: number;
  run: RunConfig;
  fault: FaultConfig | null;
  recovery: RecoveryConfig;
  assertions: AssertionConfig[];
}

export interface ScenarioSummary {
  scenario_id: string;
  name: string;
  schema_version: number;
  mode: Mode;
  config_hash: string;
  source: string;
  /** Present only if the host exposes a validated config snapshot. */
  config?: ExperimentConfig;
}

export interface ScenariosResponse {
  schema_version: number;
  scenarios: ScenarioSummary[];
}

export interface RunEvent {
  schema_version: number;
  event_id: string;
  run_id: string;
  target_boot_id: string;
  source_id: string;
  generation: number;
  seq: number;
  mono_us: number;
  kind: string;
  severity: Severity;
  data: Record<string, unknown>;
}

export interface EventEntry {
  cursor: number;
  event: RunEvent;
}

export interface EventsPage {
  run_id: string;
  events: EventEntry[];
  next_cursor: number;
  has_more: boolean;
}

export interface RunEventsInfo {
  count: number;
  bytes: number;
  sha256: string | null;
  raw_sha256: string | null;
  path: string;
}

export interface RunReportInfo {
  available: boolean;
  verdict?: Verdict;
  metrics?: Record<string, string | number | null>;
  json?: string;
  html?: string;
  sha256?: string | null;
  html_sha256?: string | null;
}

export interface RunRecord {
  run_id: string;
  state: RunState;
  verdict: Verdict;
  mode: Mode;
  data_mode: DataMode;
  scenario_id: string | null;
  config_hash: string;
  created_at: string;
  updated_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  reasons: string[];
  stop_requested: boolean;
  target: TargetHealth;
  events: RunEventsInfo;
  report: RunReportInfo;
}

export interface RunsResponse {
  runs: RunRecord[];
  limit: number;
  offset: number;
}

export interface StartRunResponse {
  run_id: string;
  state: RunState;
  data_mode: DataMode;
  scenario_id: string;
  config_hash: string;
  links: Record<string, string>;
}

export interface ReportWindow {
  start_us: number;
  duration_ms: number;
  warmup_ms: number;
  expected_cycles: number;
}

export interface ReportSamples {
  completed_cycles: number;
  skipped_cycles: number;
  latency_samples: number;
}

export interface ReportAssertion {
  metric: string;
  op: string;
  expected: string | number;
  actual: string | number | null;
  status: AssertionStatus;
}

export interface EvidenceFile {
  path: string;
  sha256: string;
}

export interface Report {
  schema_version: number;
  run_id: string;
  config: ExperimentConfig;
  config_hash: string;
  mode: Mode;
  state: RunState;
  verdict: Verdict;
  environment_id: string;
  boot_id: string;
  window: ReportWindow;
  metrics: Record<string, string | number | null>;
  samples: ReportSamples;
  assertions: ReportAssertion[];
  evidence: EvidenceFile[];
  verdict_reasons: string[];
}

export interface RoundMetrics {
  [metric: string]: string | number | null;
}

export interface RoundMember {
  run_id: string;
  state: RunState;
  verdict: Verdict;
  metrics: RoundMetrics | null;
  reasons: string[];
}

export interface ComparisonMetrics {
  metric: string;
  protected: string | number | null;
  unprotected: string | number | null;
  delta: string | number | null;
  direction: string;
  better: string;
}

export interface RoundComparison {
  metrics: Record<string, ComparisonMetrics>;
}

export interface ComparisonRound {
  round: number;
  protected: RoundMember;
  unprotected: RoundMember;
  comparison?: RoundComparison;
}

export interface AggregateMetric {
  metric: string;
  median: string | number | null;
  min: string | number | null;
  max: string | number | null;
  n: number;
  missing: number;
}

export interface Aggregate {
  config_hash: string;
  mode: Mode;
  runs: number;
  run_ids: string[];
  metrics: Record<string, AggregateMetric>;
}

export interface Comparison {
  comparison_id: string;
  state: string;
  overall_verdict: Verdict;
  scenario_id: string;
  rounds_requested: number;
  run_ids: string[];
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
  config_hash?: string;
  rounds?: number;
  round_rows?: ComparisonRound[];
  aggregates?: {
    protected: Aggregate | null;
    unprotected: Aggregate | null;
  };
  comparison_hash?: string;
  members?: {
    config_hash: string;
    protected: string[];
    unprotected: string[];
  };
}

export interface StartComparisonResponse {
  comparison_id: string;
  state: string;
  rounds: number;
  scenario_id?: string;
  run_ids?: string[];
}

// ---------------------------------------------------------------------------
// P1 read-only analysis surface

export type CapabilityStatus =
  | "enabled"
  | "supported"
  | "disabled"
  | "unsupported";

export interface Capability {
  id: string;
  label: string;
  status: CapabilityStatus;
  reason: string;
  detail?: string;
  experiments?: string[];
  scenario_ids?: string[];
}

export interface RecoveryBackend {
  id: string;
  label: string;
  status: CapabilityStatus;
  active: boolean;
  reason: string;
}

export interface CapabilitiesResponse {
  schema_version: number;
  generated_at: string;
  data_mode: DataMode | string;
  live: boolean;
  capabilities: Capability[];
  recovery: {
    active: string;
    backends: RecoveryBackend[];
  };
  diagnosis: {
    provider: "external" | "rule_based" | string;
    external_enabled: boolean;
    llm?: {
      enabled: boolean;
      provider: string;
      reason: string;
    };
  };
}

export interface IntegrityWarning {
  code: string;
  message: string;
}

export interface IntegrityGap {
  source_id: string;
  generation: number;
  missing_ranges: Array<{ start: number; end: number; count: number }>;
  missing_count: number;
}

export interface IntegritySource {
  source_id: string;
  generation: number;
  count: number;
  first_seq: number | null;
  last_seq: number | null;
}

export interface DroppedNotification {
  event_id: string;
  source_id: string;
  count: number;
  reason: string;
}

export interface RunIntegrity {
  schema_version: number;
  kind: string;
  generated_at: string;
  run_id: string;
  data_mode: DataMode | string;
  live: boolean;
  verification_scope: string;
  status: "COMPLETE" | "INCOMPLETE";
  complete: boolean;
  verifier: {
    name: string;
    host_version: string;
    report_schema_version: number;
    event_schema_version: number;
  };
  run: {
    state: RunState | string;
    verdict: Verdict | string | null;
    terminal: boolean;
    finished_at: string | null;
  };
  events: {
    count: number;
    recorded_count: number | null;
    bytes: number;
    recorded_bytes: number | null;
    sha256: string | null;
    recorded_sha256: string | null;
    sha256_matches: boolean | null;
    path: string;
  };
  sequence: {
    gaps: IntegrityGap[];
    gap_count: number;
    missing_total: number;
    duplicates: unknown[];
    duplicate_total: number;
    sources: IntegritySource[];
  };
  dropped_records: {
    total: number;
    notification_total: number;
    source_summary_total: number;
    notifications: DroppedNotification[];
    sources: Array<{ source_id: string; count: number }>;
  };
  truncated: boolean;
  incomplete: boolean;
  warnings: IntegrityWarning[];
  parse_errors: Array<{ line: number | null; error: string }>;
  report: {
    available: boolean;
    state: string | null;
    verdict: Verdict | string | null;
    sha256: string | null;
    sha256_matches: boolean | null;
  };
}

export type EdgeBasis = "confirmed" | "rule_inferred" | "temporal_only";

export interface GraphEvidenceRef {
  event_id: string;
  seq: number;
  source_id: string;
  kind: string;
  mono_us: number;
}

export interface CausalNode {
  node_id: string;
  kind: string;
  label: string;
  service: string | null;
  generation: number | null;
  event_ids: string[];
  attributes: Record<string, unknown>;
}

export interface CausalEdge {
  edge_id: string;
  source: string;
  target: string;
  relation: string;
  basis: EdgeBasis;
  confidence: number;
  rule: string | null;
  rationale: string;
  evidence: GraphEvidenceRef[];
}

export interface GraphWarning {
  code: string;
  message: string;
  event_ids: string[];
}

export interface CausalGraph {
  schema_version: number;
  run_id: string;
  integrity: "complete" | "incomplete" | string;
  mode: Mode | string | null;
  summary: {
    node_count: number;
    edge_count: number;
    warning_count: number;
    counts_by_kind: Record<string, number>;
    counts_by_relation: Record<string, number>;
    counts_by_basis: Record<string, number>;
  };
  nodes: CausalNode[];
  edges: CausalEdge[];
  warnings: GraphWarning[];
}

export interface CausalityResponse {
  schema_version: number;
  kind: string;
  generated_at: string;
  run_id: string;
  data_mode: DataMode | string;
  provenance: {
    run_id: string;
    data_mode: string;
    live: boolean;
    verification_scope: string;
    labels: string[];
    host_version: string;
  };
  report: { available: boolean; sha256: string | null };
  events: { count: number; bytes: number };
  graph: CausalGraph;
}

export interface Diagnosis {
  provenance: string;
  probable_root_cause: string;
  supporting_evidence: Array<{
    event_id: string;
    [key: string]: unknown;
  }>;
  affected_components: string[];
  recovery_explanation: string;
  confidence: { level: string; score: number };
  recommended_actions: string[];
  uncertainty: string[];
  limitations: string[];
  provider_error: string | null;
}

export interface LlmClaim {
  text: string;
  event_ids: string[];
  verified_event_ids: string[];
  unverified_event_ids: string[];
  status: "verified" | "partially_verified" | "unverified" | string;
}

export interface LlmDiagnosis {
  root_cause: LlmClaim;
  affected_components: string[];
  recovery_explanation: LlmClaim;
  claims: LlmClaim[];
  confidence: {
    level: string;
    score: number;
    model_level: string;
    capped: boolean;
    cap_reason: string | null;
  };
  recommended_actions: string[];
  uncertainty: string[];
  missing_evidence: string[];
}

export interface LlmDiagnosisEnvelope {
  enabled: boolean;
  available: boolean;
  status: "available" | "llm_unavailable" | "disabled" | string;
  label: "llm" | null;
  provider: string;
  model?: string | null;
  model_source?: string | null;
  response_id?: string | null;
  usage?: Record<string, number | null>;
  prompt_sha256?: string | null;
  latency_ms?: number | null;
  attempts?: number | null;
  generated_at?: string | null;
  reason?: string | null;
  code?: string | null;
  http_status?: number | null;
  diagnosis?: LlmDiagnosis | null;
  validation?: {
    schema_valid?: boolean;
    citation_check?: {
      verified_event_ids?: number;
      unverified_event_ids?: number;
      rejected_event_ids?: string[];
      claims_verified?: number;
      claims_unverified?: number;
    };
    confidence_cap_applied?: boolean;
    cap_reason?: string | null;
    attempts?: number;
    requested_model?: string;
    model_source?: string;
  } | null;
  artifact?: { name?: string; sha256?: string | null } | null;
  provider_detail?: { name?: string; base_url?: string } | null;
}

export interface DiagnosisResponse {
  schema_version: number;
  kind: string;
  generated_at: string;
  run_id: string;
  data_mode: DataMode | string;
  provider: {
    configured: boolean;
    external_enabled: boolean;
    provenance: string;
  };
  diagnosis: Diagnosis;
  llm_diagnosis?: LlmDiagnosisEnvelope | null;
  report?: { available: boolean; sha256: string | null };
}

export interface BatchMetricStats {
  n?: number;
  mean?: string | number | null;
  median?: string | number | null;
  p95?: string | number | null;
  min?: string | number | null;
  max?: string | number | null;
}

export interface BatchEntry {
  entry_id: string;
  scenario_id: string;
  experiment?: string;
  mode: Mode;
  rounds?: number;
  verdict: Verdict | string;
  expect?: string;
  expectation_met?: boolean | null;
  thresholds?: unknown[];
  aggregate?: {
    metrics?: Record<string, BatchMetricStats>;
    [key: string]: unknown;
  };
  runs?: unknown[];
  [key: string]: unknown;
}

export interface BatchSummary {
  batch_id: string;
  file: string;
  kind: string;
  schema_version: number;
  suite: string | null;
  started_at: string | null;
  finished_at: string | null;
  data_mode: DataMode | string;
  verification_scope: string | null;
  host_only: boolean | null;
  cancelled: boolean | null;
  exit_code: number | null;
  summary: Record<string, unknown> | null;
  baseline: { comparable: boolean | null; reason: string | null } | null;
}

export interface BatchesResponse {
  schema_version: number;
  directory: string;
  count: number;
  batches: BatchSummary[];
  invalid: Array<{ file: string; reason: string }>;
}

export interface BatchResult {
  schema_version: number;
  kind: string;
  batch_id: string;
  started_at: string;
  finished_at: string;
  suite: {
    name?: string;
    schema_version?: number;
    [key: string]: unknown;
  };
  backend?: {
    data_mode?: string;
    transport?: string;
    build_id?: string | null;
    source_revision?: string | null;
  };
  data_mode: DataMode | string;
  verification_scope: string;
  host_only: boolean;
  verifier?: Record<string, unknown>;
  cancelled: boolean;
  cancel_reason?: string | null;
  entries: BatchEntry[];
  summary: Record<string, unknown>;
  baseline?: {
    comparable?: boolean;
    reason?: string | null;
    entries?: Array<{
      entry_id: string;
      metrics?: Record<string, { delta?: Record<string, unknown> }>;
      [key: string]: unknown;
    }>;
    [key: string]: unknown;
  } | null;
  exit_code: number;
  file: string;
}

export type BatchDetail = BatchResult;

// ---------------------------------------------------------------------------
// P1-07 recorded observability overhead benchmark (read-only receipt summary)

export interface BenchmarkSample {
  n?: number | null;
  median?: string | number | null;
  p95?: string | number | null;
  min?: string | number | null;
  max?: string | number | null;
}

export interface BenchmarkConfiguration {
  id: string;
  runs_recorded?: number | null;
  runs_passed?: number | null;
  samples: Record<string, BenchmarkSample>;
}

export interface BenchmarkComparisonMetric {
  metric: string;
  n_baseline?: number | null;
  n_treatment?: number | null;
  baseline_median?: string | number | null;
  treatment_median?: string | number | null;
  median_difference?: string | number | null;
  ci95_low?: string | number | null;
  ci95_high?: string | number | null;
  distinguishable?: boolean | null;
  note: string;
}

export interface BenchmarkComparisonGroup {
  id: string;
  baseline_config: string;
  treatment_config: string;
  baseline_runs?: number | null;
  treatment_runs?: number | null;
  metrics: BenchmarkComparisonMetric[];
}

export interface OverheadBenchmark {
  schema_version: number;
  kind: string;
  benchmark_id: string;
  receipt: string;
  case: string;
  classification: string | null;
  result: string | null;
  session: string | null;
  build_id: string | null;
  source_revision: string | null;
  started_utc: string | null;
  finished_utc: string | null;
  protocol: {
    rounds?: number | null;
    configs: string[];
    statistics: Record<string, unknown>;
    workload: Record<string, unknown>;
  };
  configurations: BenchmarkConfiguration[];
  comparisons: BenchmarkComparisonGroup[];
  limitations: string[];
  checks: Record<string, unknown>;
}
