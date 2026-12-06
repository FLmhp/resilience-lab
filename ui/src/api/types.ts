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
