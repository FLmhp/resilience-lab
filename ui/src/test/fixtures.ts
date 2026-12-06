import type {
  Comparison,
  ExperimentConfig,
  Report,
  RunEvent,
  RunRecord
} from "../api/types";

export const RUN_ID = "d372f099-8a02-4f63-abbb-9be6b4cf6418";
export const RUN_ID_2 = "2d588112-d744-42c3-b6f5-e6a388ff03a7";
export const RUN_ID_3 = "ed6a4950-fcd6-4492-9801-bdb1b4034738";
export const COMPARISON_ID = "744784a7-87a5-44a4-b44f-9c81f6392705";
export const BOOT_ID = "d38984f9-4e5d-461c-a500-debb606a0af2";
export const HASH = "7c3fe4cb4bbd52131e1a30e805001ac702773ec345ab400be383fa2b57ef275f";

export const experiment: ExperimentConfig = {
  schema_version: 1,
  name: "fusion-crash",
  workload: "virtual_sdv",
  seed: 42,
  run: {
    duration_ms: 12000,
    warmup_ms: 2000,
    period_us: 10000,
    deadline_us: 10000,
    mode: "protected",
    ipc_timeout_us: 3000,
    max_sample_age_us: 60000
  },
  fault: {
    id: "crash-1",
    type: "process_crash",
    target: "fusion",
    at_ms: 4000
  },
  recovery: {
    restart: true,
    max_restarts: 3,
    backoff_ms: 100,
    stable_cycles: 3
  },
  assertions: [
    { metric: "control.deadline_miss_rate", op: "<=", value: 0.01 },
    { metric: "control.valid_output_rate", op: ">=", value: 0.99 },
    { metric: "recovery.duration_ms", op: "<=", value: 500 },
    { metric: "telemetry.required_dropped", op: "==", value: 0 }
  ]
};

export const connectedTarget = {
  configured: true,
  state: "CONNECTED",
  transport: "ssh-tcp-forward",
  last_error: null
};

export function runEvent(
  kind: string,
  seq: number,
  monoUs: number,
  data: Record<string, unknown> = {},
  overrides: Partial<RunEvent> = {}
): RunEvent {
  const sourceId = overrides.source_id ?? "supervisor";
  return {
    schema_version: 1,
    event_id: `${RUN_ID}/${sourceId}/1/${seq}`,
    run_id: RUN_ID,
    target_boot_id: BOOT_ID,
    source_id: sourceId,
    generation: 1,
    seq,
    mono_us: monoUs,
    kind,
    severity: "INFO",
    data,
    ...overrides
  };
}

export function runStartEvent(): RunEvent {
  return runEvent("RUN_START", 1, 5_000_000, {
    config_hash: HASH,
    mode: "protected",
    start_us: 5_000_000,
    duration_us: 12_000_000,
    expected_sources: ["sensor", "fusion", "control", "supervisor"],
    environment_id: "qnx-vm"
  });
}

export function cycleEvent(index: number): RunEvent {
  const release = 5_000_000 + index * 10_000;
  return runEvent(
    "CONTROL_CYCLE",
    2 + index,
    release + 2300,
    {
      cycle_index: index,
      release_us: release,
      start_us: release + 50,
      finish_us: release + 2300,
      deadline_us: release + 10_000,
      output_mode: "NORMAL",
      output_valid: true,
      request_id: `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`,
      speed_mm_s: 8000
    },
    { source_id: "control" }
  );
}

export function runRecord(overrides: Partial<RunRecord> = {}): RunRecord {
  return {
    run_id: RUN_ID,
    state: "RUNNING",
    verdict: "NOT_EVALUATED",
    mode: "protected",
    data_mode: "live",
    scenario_id: "fusion-crash",
    config_hash: HASH,
    created_at: "2026-12-05T12:00:00Z",
    updated_at: "2026-12-05T12:00:04Z",
    started_at: "2026-12-05T12:00:01Z",
    finished_at: null,
    reasons: [],
    stop_requested: false,
    target: connectedTarget,
    events: {
      count: 2,
      bytes: 2400,
      sha256: null,
      raw_sha256: null,
      path: "events.ndjson"
    },
    report: { available: false },
    ...overrides
  };
}

export function reportFixture(
  verdict: Report["verdict"],
  overrides: Partial<Report> = {}
): Report {
  const failed = verdict === "FAIL";
  const invalid = verdict === "INVALID";
  return {
    schema_version: 1,
    run_id: RUN_ID,
    config: experiment,
    config_hash: HASH,
    mode: "protected",
    state: "COMPLETED",
    verdict,
    environment_id: "qnx-vm",
    boot_id: BOOT_ID,
    window: {
      start_us: 5_000_000,
      duration_ms: 12000,
      warmup_ms: 2000,
      expected_cycles: 1200
    },
    metrics: {
      "control.deadline_miss_rate": invalid ? null : failed ? 0.08 : 0,
      "control.valid_output_rate": invalid ? null : failed ? 0.92 : 1,
      "recovery.duration_ms": invalid ? null : 190,
      "telemetry.required_dropped": invalid ? null : 0
    },
    samples: {
      completed_cycles: invalid ? 900 : 1200,
      skipped_cycles: invalid ? 300 : 0,
      latency_samples: invalid ? 900 : 1200
    },
    assertions: [
      {
        metric: "control.deadline_miss_rate",
        op: "<=",
        expected: 0.01,
        actual: invalid ? null : failed ? 0.08 : 0,
        status: invalid ? "INVALID" : failed ? "FAIL" : "PASS"
      },
      {
        metric: "control.valid_output_rate",
        op: ">=",
        expected: 0.99,
        actual: invalid ? null : failed ? 0.92 : 1,
        status: invalid ? "INVALID" : failed ? "FAIL" : "PASS"
      },
      {
        metric: "recovery.duration_ms",
        op: "<=",
        expected: 500,
        actual: invalid ? null : 190,
        status: invalid ? "INVALID" : "PASS"
      },
      {
        metric: "telemetry.required_dropped",
        op: "==",
        expected: 0,
        actual: invalid ? null : 0,
        status: invalid ? "INVALID" : "PASS"
      }
    ],
    evidence: [
      { path: "events.ndjson", sha256: "b".repeat(64) },
      { path: "config.json", sha256: "c".repeat(64) },
      { path: "verification.json", sha256: "d".repeat(64) }
    ],
    verdict_reasons: invalid
      ? ["REQUIRED_SOURCE_MISSING: control telemetry incomplete"]
      : failed
        ? ["deadline miss rate 0.08 exceeds 0.01"]
        : [],
    ...overrides
  };
}

export function comparisonFixture(): Comparison {
  const metrics = {
    "control.deadline_miss_rate": {
      metric: "control.deadline_miss_rate",
      protected: "0.004",
      unprotected: "0.05",
      delta: "0.046",
      direction: "lower",
      better: "protected"
    },
    "control.valid_output_rate": {
      metric: "control.valid_output_rate",
      protected: "1",
      unprotected: "0.96",
      delta: "-0.04",
      direction: "higher",
      better: "protected"
    },
    "recovery.duration_ms": {
      metric: "recovery.duration_ms",
      protected: "190",
      unprotected: "0",
      delta: "-190",
      direction: "lower",
      better: "unprotected"
    },
    "telemetry.required_dropped": {
      metric: "telemetry.required_dropped",
      protected: "0",
      unprotected: "0",
      delta: "0",
      direction: "lower",
      better: "equal"
    }
  };

  const round = (index: number, protectedRun: string, unprotectedRun: string) => ({
    round: index,
    protected: {
      run_id: protectedRun,
      state: "COMPLETED" as const,
      verdict: "PASS" as const,
      metrics: {
        "control.deadline_miss_rate": index === 1 ? "0.002" : "0.006",
        "control.valid_output_rate": "1",
        "recovery.duration_ms": index === 1 ? "180" : "200",
        "telemetry.required_dropped": 0
      },
      reasons: []
    },
    unprotected: {
      run_id: unprotectedRun,
      state: "COMPLETED" as const,
      verdict: "PASS" as const,
      metrics: {
        "control.deadline_miss_rate": index === 1 ? "0.04" : "0.06",
        "control.valid_output_rate": "0.96",
        "recovery.duration_ms": null,
        "telemetry.required_dropped": 0
      },
      reasons: []
    },
    comparison: { metrics }
  });

  return {
    comparison_id: COMPARISON_ID,
    state: "COMPLETED",
    overall_verdict: "PASS",
    scenario_id: "fusion-crash",
    rounds_requested: 2,
    run_ids: [RUN_ID, RUN_ID_2, RUN_ID_3, "4d5a3176-7275-4a4b-b75f-21c384be34a9"],
    error: null,
    started_at: "2026-12-05T12:00:00Z",
    finished_at: "2026-12-05T12:04:00Z",
    config_hash: HASH,
    rounds: 2,
    round_rows: [
      round(1, RUN_ID, RUN_ID_2),
      round(2, RUN_ID_3, "4d5a3176-7275-4a4b-b75f-21c384be34a9")
    ],
    aggregates: {
      protected: {
        config_hash: HASH,
        mode: "protected",
        runs: 2,
        run_ids: [RUN_ID, RUN_ID_3],
        metrics: {
          "control.deadline_miss_rate": {
            metric: "control.deadline_miss_rate",
            median: "0.004",
            min: "0.002",
            max: "0.006",
            n: 2,
            missing: 0
          },
          "control.valid_output_rate": {
            metric: "control.valid_output_rate",
            median: "1",
            min: "1",
            max: "1",
            n: 2,
            missing: 0
          },
          "recovery.duration_ms": {
            metric: "recovery.duration_ms",
            median: "190",
            min: "180",
            max: "200",
            n: 2,
            missing: 0
          },
          "telemetry.required_dropped": {
            metric: "telemetry.required_dropped",
            median: "0",
            min: "0",
            max: "0",
            n: 2,
            missing: 0
          }
        }
      },
      unprotected: {
        config_hash: HASH,
        mode: "unprotected",
        runs: 2,
        run_ids: [RUN_ID_2, "4d5a3176-7275-4a4b-b75f-21c384be34a9"],
        metrics: {
          "control.deadline_miss_rate": {
            metric: "control.deadline_miss_rate",
            median: "0.05",
            min: "0.04",
            max: "0.06",
            n: 2,
            missing: 0
          },
          "control.valid_output_rate": {
            metric: "control.valid_output_rate",
            median: "0.96",
            min: "0.96",
            max: "0.96",
            n: 2,
            missing: 0
          },
          "recovery.duration_ms": {
            metric: "recovery.duration_ms",
            median: null,
            min: null,
            max: null,
            n: 0,
            missing: 2
          },
          "telemetry.required_dropped": {
            metric: "telemetry.required_dropped",
            median: "0",
            min: "0",
            max: "0",
            n: 2,
            missing: 0
          }
        }
      }
    },
    comparison_hash: "e".repeat(64),
    members: {
      config_hash: HASH,
      protected: [RUN_ID, RUN_ID_3],
      unprotected: [RUN_ID_2, "4d5a3176-7275-4a4b-b75f-21c384be34a9"]
    }
  };
}

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" }
  });
}

export function errorResponse(
  status: number,
  code: string,
  message: string,
  retryable: boolean
): Response {
  return jsonResponse({ error: { code, message, retryable } }, status);
}
