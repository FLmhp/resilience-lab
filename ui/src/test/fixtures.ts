import type {
  BatchResult,
  BenchmarkSample,
  CapabilitiesResponse,
  CausalGraph,
  CausalityResponse,
  Comparison,
  DiagnosisResponse,
  ExperimentConfig,
  LlmDiagnosisEnvelope,
  OverheadBenchmark,
  Report,
  RunEvent,
  RunIntegrity,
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

export function integrityFixture(
  overrides: Partial<RunIntegrity> = {}
): RunIntegrity {
  return {
    schema_version: 1,
    kind: "run-integrity",
    generated_at: "2026-12-05T12:00:15Z",
    run_id: RUN_ID,
    data_mode: "replay",
    live: false,
    verification_scope: "REPLAY",
    status: "INCOMPLETE",
    complete: false,
    verifier: {
      name: "resiliencelab.evidence",
      host_version: "0.1.0",
      report_schema_version: 1,
      event_schema_version: 1
    },
    run: {
      state: "COMPLETED",
      verdict: "PASS",
      terminal: true,
      finished_at: "2026-12-05T12:00:14Z"
    },
    events: {
      count: 2390,
      recorded_count: 2400,
      bytes: 1200000,
      recorded_bytes: 1210000,
      sha256: "a".repeat(64),
      recorded_sha256: "b".repeat(64),
      sha256_matches: false,
      path: "events.ndjson"
    },
    sequence: {
      gaps: [
        {
          source_id: "control",
          generation: 1,
          missing_ranges: [{ start: 1201, end: 1210, count: 10 }],
          missing_count: 10
        }
      ],
      gap_count: 1,
      missing_total: 10,
      duplicates: [],
      duplicate_total: 0,
      sources: [
        {
          source_id: "control",
          generation: 1,
          count: 2390,
          first_seq: 1,
          last_seq: 2400
        }
      ]
    },
    dropped_records: {
      total: 154,
      notification_total: 154,
      source_summary_total: 154,
      notifications: [
        {
          event_id: `${RUN_ID}/supervisor/1/2401`,
          source_id: "control",
          count: 154,
          reason: "ring_full"
        }
      ],
      sources: [{ source_id: "control", count: 154 }]
    },
    truncated: false,
    incomplete: true,
    warnings: [
      { code: "SEQ_GAP", message: "10 missing sequence number(s)" },
      { code: "DROPPED_RECORDS", message: "154 telemetry record(s) reported dropped" }
    ],
    parse_errors: [],
    report: {
      available: true,
      state: "COMPLETED",
      verdict: "PASS",
      sha256: "c".repeat(64),
      sha256_matches: true
    },
    ...overrides
  };
}

export function causalGraphFixture(
  overrides: Partial<CausalGraph> = {}
): CausalGraph {
  return {
    schema_version: 1,
    run_id: RUN_ID,
    integrity: "complete",
    mode: "protected",
    summary: {
      node_count: 5,
      edge_count: 3,
      warning_count: 0,
      counts_by_kind: {
        service: 2,
        fault_event: 1,
        fallback_event: 1,
        recovery_event: 1
      },
      counts_by_relation: {
        explicit_dependency: 1,
        observed_propagation: 1,
        mitigation: 1
      },
      counts_by_basis: { confirmed: 1, rule_inferred: 1, temporal_only: 1 }
    },
    nodes: [
      {
        node_id: "service:fusion",
        kind: "service",
        label: "fusion",
        service: "fusion",
        generation: null,
        event_ids: [],
        attributes: {}
      },
      {
        node_id: "service:control",
        kind: "service",
        label: "control",
        service: "control",
        generation: null,
        event_ids: [],
        attributes: {}
      },
      {
        node_id: "fault:1",
        kind: "fault_event",
        label: "FAULT_APPLIED process_crash",
        service: null,
        generation: null,
        event_ids: [`${RUN_ID}/supervisor/1/20`],
        attributes: {}
      },
      {
        node_id: "fallback:1",
        kind: "fallback_event",
        label: "FALLBACK_ENTER control",
        service: null,
        generation: null,
        event_ids: [`${RUN_ID}/control/1/21`],
        attributes: {}
      },
      {
        node_id: "recovery:1",
        kind: "recovery_event",
        label: "RECOVERY_STABLE fusion",
        service: null,
        generation: null,
        event_ids: [`${RUN_ID}/control/1/30`],
        attributes: {}
      }
    ],
    edges: [
      {
        edge_id: "edge-confirmed",
        source: "fault:1",
        target: "service:fusion",
        relation: "observed_propagation",
        basis: "confirmed",
        confidence: 1,
        rule: "fault_target_process_exit",
        rationale: "The fault target exited after FAULT_APPLIED.",
        evidence: [
          {
            event_id: `${RUN_ID}/supervisor/1/20`,
            seq: 20,
            source_id: "supervisor",
            kind: "FAULT_APPLIED",
            mono_us: 5_000_000
          }
        ]
      },
      {
        edge_id: "edge-rule",
        source: "fault:1",
        target: "fallback:1",
        relation: "mitigation",
        basis: "rule_inferred",
        confidence: 0.8,
        rule: "fallback_after_fault_target_loss",
        rationale: "Control fell back after the target loss.",
        evidence: [
          {
            event_id: `${RUN_ID}/control/1/21`,
            seq: 21,
            source_id: "control",
            kind: "FALLBACK_ENTER",
            mono_us: 5_000_100
          }
        ]
      },
      {
        edge_id: "edge-temporal",
        source: "fallback:1",
        target: "recovery:1",
        relation: "temporal_association",
        basis: "temporal_only",
        confidence: 0.2,
        rule: null,
        rationale: "Temporal proximity only; not proven causality.",
        evidence: [
          {
            event_id: `${RUN_ID}/control/1/21`,
            seq: 21,
            source_id: "control",
            kind: "FALLBACK_ENTER",
            mono_us: 5_000_100
          }
        ]
      }
    ],
    warnings: [],
    ...overrides
  };
}

export function causalityFixture(
  overrides: Partial<CausalityResponse> = {}
): CausalityResponse {
  return {
    schema_version: 1,
    kind: "run-causality",
    generated_at: "2026-12-05T12:00:15Z",
    run_id: RUN_ID,
    data_mode: "replay",
    provenance: {
      run_id: RUN_ID,
      data_mode: "replay",
      live: false,
      verification_scope: "REPLAY",
      labels: ["REPLAY"],
      host_version: "0.1.0"
    },
    report: { available: true, sha256: "c".repeat(64) },
    events: { count: 2400, bytes: 1200000 },
    graph: causalGraphFixture(),
    ...overrides
  };
}

export function diagnosisFixture(
  overrides: Partial<DiagnosisResponse> = {}
): DiagnosisResponse {
  return {
    schema_version: 1,
    kind: "run-diagnosis",
    generated_at: "2026-12-05T12:00:15Z",
    run_id: RUN_ID,
    data_mode: "replay",
    provider: {
      configured: false,
      external_enabled: false,
      provenance: "rule_based"
    },
    diagnosis: {
      provenance: "rule_based",
      probable_root_cause:
        "The injected process crash terminated fusion; the supervisor restarted it.",
      supporting_evidence: [
        {
          event_id: `${RUN_ID}/supervisor/1/20`,
          source_id: "supervisor",
          kind: "FAULT_APPLIED",
          seq: 20
        }
      ],
      affected_components: ["fusion", "control", "supervisor"],
      recovery_explanation:
        "A new fusion generation reached RECOVERY_STABLE and Control exited fallback.",
      confidence: { level: "high", score: 0.9 },
      recommended_actions: ["Keep the raw events with the report."],
      uncertainty: ["The fault is injected; this does not prove external behaviour."],
      limitations: ["Host-only advisory diagnosis."],
      provider_error: null
    },
    report: { available: true, sha256: "c".repeat(64) },
    ...overrides
  };
}

export function llmDiagnosisFixture(
  overrides: Partial<LlmDiagnosisEnvelope> = {}
): LlmDiagnosisEnvelope {
  const verifiedId = `${RUN_ID}/supervisor/1/20`;
  return {
    enabled: true,
    available: true,
    status: "available",
    label: "llm",
    provider: "deepseek",
    model: "deepseek-chat",
    model_source: "preferred_listed",
    response_id: "chatcmpl-fixture",
    usage: { prompt_tokens: 1200, completion_tokens: 210, total_tokens: 1410 },
    prompt_sha256: "d".repeat(64),
    latency_ms: 1840.5,
    attempts: 1,
    generated_at: "2026-12-05T12:00:16Z",
    reason: null,
    diagnosis: {
      root_cause: {
        text: "LLM advisory: the injected crash removed fusion.",
        event_ids: [verifiedId],
        verified_event_ids: [verifiedId],
        unverified_event_ids: [],
        status: "verified"
      },
      affected_components: ["fusion", "supervisor"],
      recovery_explanation: {
        text: "A new generation reached stable recovery.",
        event_ids: [verifiedId],
        verified_event_ids: [verifiedId],
        unverified_event_ids: [],
        status: "verified"
      },
      claims: [],
      confidence: {
        level: "medium",
        score: 0.6,
        model_level: "high",
        capped: true,
        cap_reason: "1 cited event id did not match the stored event stream"
      },
      recommended_actions: ["Keep the raw events with the report."],
      uncertainty: ["Model output is advisory."],
      missing_evidence: []
    },
    validation: {
      schema_valid: true,
      citation_check: {
        verified_event_ids: 2,
        unverified_event_ids: 0,
        rejected_event_ids: [],
        claims_verified: 2,
        claims_unverified: 0
      },
      confidence_cap_applied: true,
      cap_reason: "1 cited event id did not match the stored event stream",
      attempts: 1,
      requested_model: "deepseek-chat",
      model_source: "preferred_listed"
    },
    artifact: { name: "llm-diagnosis.json", sha256: "e".repeat(64) },
    provider_detail: { name: "deepseek", base_url: "https://api.deepseek.com" },
    ...overrides
  };
}

export function capabilitiesFixture(
  overrides: Partial<CapabilitiesResponse> = {}
): CapabilitiesResponse {
  return {
    schema_version: 1,
    generated_at: "2026-12-05T12:00:00Z",
    data_mode: "replay",
    live: false,
    capabilities: [
      {
        id: "kernel_trace",
        label: "Kernel trace",
        status: "unsupported",
        reason:
          "tracelogger: tracelog_start: Operation not permitted (the runner account has no trace privilege)",
        detail:
          "The P1-03 probe found /system/bin/tracelogger but the bounded 1 s capture was denied; no kernel timeline is shown."
      },
      {
        id: "ham",
        label: "HAM recovery backend",
        status: "unsupported",
        reason:
          "HAM is not present in the target SDK or guest image; no lawful HAM component is available to compare"
      },
      {
        id: "cpu_load",
        label: "CPU load experiment",
        status: "enabled",
        reason: "the experiment file is present and the scenario is allowlisted",
        experiments: ["cpu-load.yaml"],
        scenario_ids: ["cpu-load"]
      },
      {
        id: "sensor_fault",
        label: "Sensor fault experiment",
        status: "disabled",
        reason:
          "the experiment file exists but no matching scenario is in the orchestrator allowlist",
        experiments: ["sensor-fault.yaml"],
        scenario_ids: []
      },
      {
        id: "ai_llm",
        label: "AI/LLM diagnosis",
        status: "disabled",
        reason:
          "no external diagnosis provider is configured; diagnoses are rule_based and never call out"
      },
      {
        id: "resource_manager",
        label: "Resource manager device (P2-02)",
        status: "disabled",
        reason:
          "optional: source, opt-in build wiring and host cross-compilation are implemented, but live QNX validation is BLOCKED — resmgr_attach needs PROCMGR_AID_PATHSPACE and the ordinary project account was denied (Operation not permitted)",
        detail:
          "No /dev/resiliencelab node attached, so client read, devctl query and fault self-expiry are NOT_RUN. No live validation is claimed."
      },
      {
        id: "multi_target",
        label: "Multi-target execution",
        status: "disabled",
        reason: "the orchestrator owns one target at a time"
      }
    ],
    recovery: {
      active: "supervisor",
      backends: [
        {
          id: "supervisor",
          label: "Supervisor",
          status: "enabled",
          active: true,
          reason: "the active local recovery backend"
        },
        {
          id: "ham",
          label: "HAM",
          status: "unsupported",
          active: false,
          reason:
            "HAM is not present in the target SDK or guest image; no lawful HAM component is available to compare"
        }
      ]
    },
    diagnosis: { provider: "rule_based", external_enabled: false },
    ...overrides
  };
}

export function batchResultFixture(
  overrides: Partial<BatchResult> = {}
): BatchResult {
  return {
    schema_version: 1,
    kind: "batch-result",
    batch_id: "bd3e72b6-4a00-4e44-92aa-7743bc3f0f76",
    started_at: "2026-12-06T00:00:00Z",
    finished_at: "2026-12-06T00:04:00Z",
    suite: { name: "p0-regression", schema_version: 1 },
    backend: {
      data_mode: "replay",
      transport: "fixture",
      build_id: null,
      source_revision: null
    },
    data_mode: "replay",
    verification_scope: "HOST_ONLY",
    host_only: true,
    verifier: { host_version: "0.1.0" },
    cancelled: false,
    cancel_reason: null,
    entries: [
      {
        entry_id: "p0-crash-protected",
        scenario_id: "fusion-crash",
        mode: "protected",
        rounds: 2,
        verdict: "PASS",
        expect: "required",
        expectation_met: true,
        aggregate: {
          metrics: {
            "control.deadline_miss_rate": {
              n: 2,
              mean: "0",
              median: "0",
              p95: "0",
              min: "0",
              max: "0"
            },
            "control.valid_output_rate": {
              n: 2,
              mean: "1",
              median: "1",
              p95: "1",
              min: "1",
              max: "1"
            },
            "recovery.duration_ms": {
              n: 2,
              mean: "190",
              median: "190",
              p95: "200",
              min: "180",
              max: "200"
            },
            "telemetry.required_dropped": {
              n: 2,
              mean: "0",
              median: "0",
              p95: "0",
              min: "0",
              max: "0"
            }
          }
        },
        runs: []
      },
      {
        entry_id: "p0-delay-protected",
        scenario_id: "fusion-delay",
        mode: "protected",
        rounds: 1,
        verdict: "INVALID",
        expect: "required",
        expectation_met: false,
        aggregate: {
          metrics: {
            "control.deadline_miss_rate": {
              n: 1,
              mean: "0.101",
              median: "0.101",
              p95: "0.101",
              min: "0.101",
              max: "0.101"
            },
            "control.valid_output_rate": {
              n: 1,
              mean: "0.914",
              median: "0.914",
              p95: "0.914",
              min: "0.914",
              max: "0.914"
            },
            "recovery.duration_ms": {
              n: 0,
              mean: null,
              median: null,
              p95: null,
              min: null,
              max: null
            },
            "telemetry.required_dropped": {
              n: 1,
              mean: "0",
              median: "0",
              p95: "0",
              min: "0",
              max: "0"
            }
          }
        },
        runs: []
      }
    ],
    summary: {
      entries: 2,
      verdicts: { PASS: 1, FAIL: 0, INVALID: 1, BLOCKED: 0, CANCELLED: 0 }
    },
    baseline: {
      comparable: true,
      reason: null,
      entries: [
        {
          entry_id: "p0-crash-protected",
          metrics: {
            "recovery.duration_ms": {
              delta: { mean: "-10", median: "-10", p95: "-15" }
            }
          }
        }
      ]
    },
    exit_code: 2,
    file: "batch.json",
    ...overrides
  };
}

// At n = 8 the across-run nearest-rank p95 equals the observed maximum.
function benchmarkSample(
  median: string,
  min: string,
  max: string
): BenchmarkSample {
  return { n: 8, median, p95: max, min, max };
}

const NOT_DISTINGUISHABLE =
  "not distinguishable inside run-to-run noise (95% bootstrap CI includes 0)";

export function overheadBenchmarkFixture(
  overrides: Partial<OverheadBenchmark> = {}
): OverheadBenchmark {
  return {
    schema_version: 1,
    kind: "p1-benchmark-comparison",
    benchmark_id: "p1-07-overhead",
    receipt: "artifacts/baseline/p0-g3/p1-07-overhead.json",
    case: "p1-07-overhead",
    classification: "LIVE_QNX",
    result: "PASS",
    session: "20261206T090724Z-b89da89a",
    build_id: "20261206T084503Z-ef972fb7",
    source_revision: "ab65400a226da8b14281b94eb234ecb18027f10f",
    started_utc: "2026-12-06T09:07:24+00:00",
    finished_utc: "2026-12-06T09:20:00+00:00",
    protocol: {
      rounds: 8,
      configs: [
        "local-telemetry-off",
        "local-telemetry-on",
        "gateway-stream",
        "dashboard-0sse",
        "dashboard-3sse"
      ],
      statistics: {
        comparison:
          "2000-iteration bootstrap over run-level medians, 95% percentile CI, seed 20261206; not distinguishable when the CI includes zero"
      },
      workload: {
        experiment: "experiments/baseline.yaml",
        duration_ms: 12000,
        warmup_ms: 2000,
        period_us: 10000,
        deadline_us: 10000
      }
    },
    configurations: [
      {
        id: "local-telemetry-off",
        runs_recorded: 8,
        runs_passed: 8,
        samples: {
          "control.latency_p50_us": benchmarkSample("960", "510", "1433"),
          "control.latency_p95_us": benchmarkSample("1300", "868", "1724"),
          "control.latency_p99_us": benchmarkSample("1444.5", "1057", "1971"),
          "control.jitter_abs_p99_us": benchmarkSample("1417", "1040", "1957"),
          "control.deadline_miss_rate": benchmarkSample("0", "0", "0"),
          "control.completed_cycles": benchmarkSample("1000", "1000", "1000")
        }
      },
      {
        id: "local-telemetry-on",
        runs_recorded: 8,
        runs_passed: 8,
        samples: {
          "control.latency_p50_us": benchmarkSample("1205", "680", "1364"),
          "control.latency_p95_us": benchmarkSample("1639", "1110", "1793"),
          "control.latency_p99_us": benchmarkSample("1873", "1293", "2049"),
          "control.jitter_abs_p99_us": benchmarkSample("1853", "1273", "2001"),
          "control.deadline_miss_rate": benchmarkSample("0", "0", "0"),
          "control.completed_cycles": benchmarkSample("1000", "1000", "1000")
        }
      },
      {
        id: "gateway-stream",
        runs_recorded: 8,
        runs_passed: 8,
        samples: {
          "control.latency_p50_us": benchmarkSample("1016", "442", "1445"),
          "control.latency_p95_us": benchmarkSample("1476.5", "782", "1856"),
          "control.latency_p99_us": benchmarkSample("1714.5", "1014", "2083"),
          "control.jitter_abs_p99_us": benchmarkSample("1669.5", "984", "2062"),
          "control.deadline_miss_rate": benchmarkSample("0", "0", "0"),
          "control.completed_cycles": benchmarkSample("1000", "1000", "1000")
        }
      },
      {
        id: "dashboard-0sse",
        runs_recorded: 8,
        runs_passed: 8,
        samples: {
          "control.latency_p50_us": benchmarkSample("967", "660", "1388"),
          "control.latency_p95_us": benchmarkSample("1444", "1102", "1846"),
          "control.latency_p99_us": benchmarkSample("1664.5", "1265", "2078"),
          "control.jitter_abs_p99_us": benchmarkSample("1650.5", "1249", "2058"),
          "control.deadline_miss_rate": benchmarkSample("0", "0", "0"),
          "control.completed_cycles": benchmarkSample("1000", "1000", "1000")
        }
      },
      {
        id: "dashboard-3sse",
        runs_recorded: 8,
        runs_passed: 8,
        samples: {
          "control.latency_p50_us": benchmarkSample("673.5", "397", "1291"),
          "control.latency_p95_us": benchmarkSample("1069.5", "718", "1758"),
          "control.latency_p99_us": benchmarkSample("1304.5", "1046", "2015"),
          "control.jitter_abs_p99_us": benchmarkSample("1284.5", "1038", "1996"),
          "control.deadline_miss_rate": benchmarkSample("0", "0", "0"),
          "control.completed_cycles": benchmarkSample("1000", "1000", "1000")
        }
      }
    ],
    comparisons: [
      {
        id: "telemetry",
        baseline_config: "local-telemetry-off",
        treatment_config: "local-telemetry-on",
        baseline_runs: 8,
        treatment_runs: 8,
        metrics: [
          {
            metric: "control.latency_p50_us",
            n_baseline: 8,
            n_treatment: 8,
            baseline_median: "960",
            treatment_median: "1205",
            median_difference: 245.0,
            ci95_low: -116.0,
            ci95_high: 676.5,
            distinguishable: false,
            note: NOT_DISTINGUISHABLE
          },
          {
            metric: "control.latency_p95_us",
            n_baseline: 8,
            n_treatment: 8,
            baseline_median: "1300",
            treatment_median: "1639",
            median_difference: 339.0,
            ci95_low: -29.5,
            ci95_high: 765.0,
            distinguishable: false,
            note: NOT_DISTINGUISHABLE
          },
          {
            metric: "control.latency_p99_us",
            n_baseline: 8,
            n_treatment: 8,
            baseline_median: "1444.5",
            treatment_median: "1873",
            median_difference: 428.5,
            ci95_low: -10.0,
            ci95_high: 774.5,
            distinguishable: false,
            note: NOT_DISTINGUISHABLE
          }
        ]
      },
      {
        id: "gateway-stream",
        baseline_config: "local-telemetry-on",
        treatment_config: "gateway-stream",
        baseline_runs: 8,
        treatment_runs: 8,
        metrics: [
          {
            metric: "control.latency_p50_us",
            n_baseline: 8,
            n_treatment: 8,
            baseline_median: "1205",
            treatment_median: "1016",
            median_difference: -189.0,
            ci95_low: -376.0,
            ci95_high: 73.0,
            distinguishable: false,
            note: NOT_DISTINGUISHABLE
          },
          {
            metric: "control.latency_p95_us",
            n_baseline: 8,
            n_treatment: 8,
            baseline_median: "1639",
            treatment_median: "1476.5",
            median_difference: -162.5,
            ci95_low: -380.0,
            ci95_high: 76.0,
            distinguishable: false,
            note: NOT_DISTINGUISHABLE
          }
        ]
      },
      {
        id: "dashboard-sse",
        baseline_config: "dashboard-0sse",
        treatment_config: "dashboard-3sse",
        baseline_runs: 8,
        treatment_runs: 8,
        metrics: [
          {
            metric: "control.latency_p50_us",
            n_baseline: 8,
            n_treatment: 8,
            baseline_median: "967",
            treatment_median: "673.5",
            median_difference: -293.5,
            ci95_low: -732.0,
            ci95_high: 25.5,
            distinguishable: false,
            note: NOT_DISTINGUISHABLE
          },
          {
            metric: "control.latency_p95_us",
            n_baseline: 8,
            n_treatment: 8,
            baseline_median: "1444",
            treatment_median: "1069.5",
            median_difference: -374.5,
            ci95_low: -717.0,
            ci95_high: 77.0,
            distinguishable: false,
            note: NOT_DISTINGUISHABLE
          }
        ]
      }
    ],
    limitations: [
      "VM wall-clock and scheduler timing is not a hard real-time guarantee; differences inside run-to-run noise are reported as not distinguishable.",
      "The compiled telemetry-off path is the T02 baseline preset, which also leaves protected-mode heartbeat/notice plumbing inactive; the telemetry delta is not a collector-only measurement.",
      "N=8 runs per configuration; the across-run nearest-rank p95 equals the observed maximum at this sample size.",
      "Dashboard SSE consumers run on the same host as the runner and gateway; the measured metrics are guest control-loop metrics only.",
      "Kernel tracing was not available for this case and is NOT_RUN."
    ],
    checks: { planned_runs_recorded: true, all_runs_passed: true },
    ...overrides
  };
}

