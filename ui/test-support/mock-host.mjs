#!/usr/bin/env node
/**
 * HOST_ONLY mock for the ResilienceLab dashboard.
 *
 * This is test-support code. It serves synthetic runs, events and reports so
 * the UI can be exercised without a QNX target. It is never imported by the
 * production bundle and its health response deliberately contains
 * ``HOST_ONLY`` so the dashboard shows a persistent mock warning. Nothing it
 * returns is QNX evidence.
 *
 * Usage: node test-support/mock-host.mjs [--port 8010] [--dist dist]
 */
import { createServer } from "node:http";
import { randomUUID } from "node:crypto";
import { existsSync, readFileSync, statSync } from "node:fs";
import { extname, join, normalize, resolve } from "node:path";

const args = process.argv.slice(2);
function arg(name, fallback) {
  const index = args.indexOf(`--${name}`);
  return index >= 0 && args[index + 1] ? args[index + 1] : fallback;
}
const PORT = Number(arg("port", "8010"));
const DIST = resolve(process.cwd(), arg("dist", "dist"));

const BOOT_ID = "d38984f9-4e5d-461c-a500-debb606a0af2";
const T0 = 5_000_000;
const DURATION_US = 12_000_000;
const PERIOD_US = 10_000;
const TOTAL_CYCLES = Math.floor(DURATION_US / PERIOD_US);
const FAULT_US = T0 + 4_000_000;
const ENV_ID = "qnx-vm-mock";

const CONFIGS = {
  baseline: {
    schema_version: 1,
    name: "baseline",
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
    fault: null,
    recovery: { restart: false, max_restarts: 0, backoff_ms: 100, stable_cycles: 3 },
    assertions: [
      { metric: "control.deadline_miss_rate", op: "<=", value: 0.01 },
      { metric: "control.valid_output_rate", op: ">=", value: 0.99 },
      { metric: "telemetry.required_dropped", op: "==", value: 0 }
    ]
  },
  "fusion-crash": {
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
    recovery: { restart: true, max_restarts: 3, backoff_ms: 100, stable_cycles: 3 },
    assertions: [
      { metric: "control.deadline_miss_rate", op: "<=", value: 0.01 },
      { metric: "control.valid_output_rate", op: ">=", value: 0.99 },
      { metric: "recovery.duration_ms", op: "<=", value: 500 },
      { metric: "telemetry.required_dropped", op: "==", value: 0 }
    ]
  },
  "fusion-delay": {
    schema_version: 1,
    name: "fusion-delay",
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
      id: "delay-1",
      type: "ipc_delay",
      target: "fusion",
      at_ms: 4000,
      delay_ms: 30,
      hold_ms: 1000
    },
    recovery: { restart: false, max_restarts: 0, backoff_ms: 100, stable_cycles: 3 },
    assertions: [
      { metric: "control.deadline_miss_rate", op: "<=", value: 0.01 },
      { metric: "control.valid_output_rate", op: ">=", value: 0.99 },
      { metric: "telemetry.required_dropped", op: "==", value: 0 }
    ]
  }
};

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

function configHash(name) {
  const text = name === "fusion-crash" ? "7c3fe4cb" : name === "baseline" ? "b4150e1a" : "d31a1e77";
  return (text + "0".repeat(56)).slice(0, 64);
}

function unprotected(config) {
  const next = clone(config);
  next.run.mode = "unprotected";
  next.run.ipc_timeout_us = 30000;
  next.recovery = { restart: false, max_restarts: 0, backoff_ms: 100, stable_cycles: 3 };
  next.assertions = next.assertions.filter(
    (item) => item.metric !== "recovery.duration_ms"
  );
  return next;
}

let targetState = "CONNECTED";
const RUNS = new Map();
const EVENTS = new Map();
const activeStreams = new Map();

function eventBuilder(runId) {
  const sequence = new Map();
  const events = [];
  const add = (source, generation, monoUs, kind, data, severity = "INFO") => {
    const key = `${source}/${generation}`;
    const next = (sequence.get(key) ?? 0) + 1;
    sequence.set(key, next);
    events.push({
      schema_version: 1,
      event_id: `${runId}/${source}/${generation}/${next}`,
      run_id: runId,
      target_boot_id: BOOT_ID,
      source_id: source,
      generation,
      seq: next,
      mono_us: monoUs,
      kind,
      severity,
      data
    });
    return next;
  };
  const summary = (source, generation, monoUs) => {
    const last = (sequence.get(`${source}/${generation}`) ?? 0) + 1;
    const data = {
      first_seq: 1,
      last_seq: last,
      produced: last - 1,
      dropped: 0,
      generation
    };
    add(source, generation, monoUs, "SOURCE_SUMMARY", data);
    return { ...data, source_id: source };
  };
  return { add, summary, events };
}

function cycleData(index, finishUs, mode, valid, speed) {
  const release = T0 + index * PERIOD_US;
  return {
    cycle_index: index,
    release_us: release,
    start_us: release + 50,
    finish_us: finishUs,
    deadline_us: release + 10_000,
    output_mode: mode,
    output_valid: valid,
    request_id: `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`,
    speed_mm_s: speed
  };
}

function buildEvents(runId, variant, config) {
  const b = eventBuilder(runId);
  const mode = config.run.mode;
  const crash = variant !== "invalid" && variant !== "running";
  b.add("supervisor", 1, T0, "RUN_START", {
    config_hash: configHash(config.name),
    mode,
    start_us: T0,
    duration_us: DURATION_US,
    expected_sources: ["sensor", "fusion", "control", "supervisor"],
    environment_id: ENV_ID
  });
  for (const [service, pid] of [
    ["sensor", 101],
    ["control", 102],
    ["fusion", 103]
  ]) {
    b.add("supervisor", 1, T0 + 1000, "PROCESS_STARTED", {
      service,
      generation: 1,
      pid
    });
  }
  for (let beat = 0; beat < 20; beat += 1) {
    b.add("supervisor", 1, T0 + 50_000 + beat * 50_000, "HEARTBEAT", {
      service: "supervisor",
      generation: 1,
      state: "RUNNING",
      reason: "interval"
    });
  }

  const total = variant === "running" ? 200 : variant === "invalid" ? 600 : TOTAL_CYCLES;
  let fallbackOpen = false;
  let recoveryDone = false;
  if (crash) {
    b.add("supervisor", 1, FAULT_US - 1000, "FAULT_REQUESTED", {
      fault_id: "crash-1",
      type: "process_crash",
      target: "fusion",
      reason: "scheduled"
    });
    b.add("supervisor", 1, FAULT_US, "FAULT_APPLIED", {
      fault_id: "crash-1",
      type: "process_crash",
      target: "fusion",
      reason: "applied",
      actual_time_us: FAULT_US
    });
  }

  for (let index = 0; index < total; index += 1) {
    const release = T0 + index * PERIOD_US;
    const failedWindow =
      variant === "fail" && index >= 400 && index < 496;
    const degradedWindow =
      (variant === "pass" || variant === "running" || variant === "replay") &&
      index >= 400 &&
      index < 419;
    const outputMode = failedWindow || degradedWindow ? "DEGRADED" : "NORMAL";
    const valid = variant === "fail" && failedWindow ? false : true;
    const response = failedWindow ? 30_500 : degradedWindow ? 9_800 : 2_300;
    if (crash && index === 400) {
      b.add("control", 1, release - 120, "FALLBACK_ENTER", {
        reason: "ipc_timeout",
        service: "control",
        cycle_index: index
      });
      fallbackOpen = true;
      b.add("supervisor", 1, FAULT_US + 4000, "PROCESS_EXITED", {
        service: "fusion",
        generation: 1,
        pid: 103,
        exit_status: 9
      });
      b.add("supervisor", 1, FAULT_US + 100_000, "RECOVERY_STARTED", {
        service: "fusion",
        generation: 2,
        reason: "backoff",
        fault_id: "crash-1"
      });
      b.add("supervisor", 1, FAULT_US + 110_000, "PROCESS_STARTED", {
        service: "fusion",
        generation: 2,
        pid: 204
      });
    }
    if (crash && index === 419 && !recoveryDone) {
      recoveryDone = true;
      b.add("supervisor", 1, release - 500, "RECOVERY_STABLE", {
        service: "fusion",
        generation: 2,
        reason: "three_valid_cycles",
        fault_id: "crash-1"
      });
      if (fallbackOpen) {
        fallbackOpen = false;
        b.add("control", 1, release - 400, "FALLBACK_EXIT", {
          reason: "recovered",
          service: "control",
          cycle_index: index
        });
      }
    }
    b.add(
      "control",
      1,
      Math.min(release + response, release + 4000),
      "IPC_RESULT",
      {
        request_id: `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`,
        peer: "fusion",
        elapsed_us: failedWindow ? 30_000 : 500,
        result: failedWindow ? "TIMEOUT" : "OK",
        ...(failedWindow ? { errno: 110 } : {})
      }
    );
    b.add(
      "control",
      1,
      release + response,
      "CONTROL_CYCLE",
      {
        ...cycleData(index, release + response, outputMode, valid, 8000 + ((42 + 17 * index) % 2001)),
        ...(failedWindow ? { output_mode: "UNAVAILABLE" } : {})
      }
    );
  }

  if (variant === "running") {
    return b.events.sort((left, right) => left.mono_us - right.mono_us);
  }

  if (crash) {
    b.add("supervisor", 1, FAULT_US + 190_000, "HEARTBEAT", {
      service: "fusion",
      generation: 2,
      state: "RUNNING",
      reason: "post-recovery"
    });
  }

  if (variant === "invalid") {
    return b.events.sort((left, right) => left.mono_us - right.mono_us);
  }

  const endUs = T0 + DURATION_US;
  b.add("supervisor", 1, endUs, "CLEANUP_RESULT", {
    remaining_workloads: 0,
    active_faults: 0,
    status: "CLEAN"
  });
  const summaries = [
    b.summary("sensor", 1, endUs),
    b.summary("fusion", 2, endUs),
    b.summary("control", 1, endUs),
    b.summary("supervisor", 1, endUs)
  ];
  b.add("supervisor", 1, endUs, "RUN_END", {
    status: "COMPLETED",
    end_us: endUs,
    cleanup_ok: true,
    expected_cycles: TOTAL_CYCLES,
    source_summaries: summaries
  });
  return b.events.sort((left, right) => left.mono_us - right.mono_us);
}

function evidenceHash(seed) {
  return (seed + "0".repeat(64)).slice(0, 64);
}

function reportFor(run) {
  const config = run.config;
  const invalid = run.verdict === "INVALID";
  const failed = run.verdict === "FAIL";
  const advisory = config.run.mode === "unprotected";
  const metrics = invalid
    ? {
        "control.deadline_miss_rate": null,
        "control.valid_output_rate": null,
        "recovery.duration_ms": null,
        "telemetry.required_dropped": null
      }
    : {
        "control.deadline_miss_rate": failed ? 0.08 : advisory ? 0.05 : 0,
        "control.valid_output_rate": failed ? 0.92 : advisory ? 0.96 : 1,
        "recovery.duration_ms":
          config.assertions.some((a) => a.metric === "recovery.duration_ms")
            ? 190
            : null,
        "telemetry.required_dropped": 0
      };
  const assertions = config.assertions.map((assertion) => {
    const protectedOnlyFailure = failed || advisory;
    const status = invalid
      ? "INVALID"
      : protectedOnlyFailure &&
          (assertion.metric === "control.deadline_miss_rate" ||
            assertion.metric === "control.valid_output_rate")
        ? "FAIL"
        : "PASS";
    return {
      metric: assertion.metric,
      op: assertion.op,
      expected: assertion.value,
      actual: invalid ? null : metrics[assertion.metric],
      status
    };
  });
  return {
    schema_version: 1,
    run_id: run.run_id,
    config,
    config_hash: run.config_hash,
    mode: config.run.mode,
    state: "COMPLETED",
    verdict: run.verdict,
    environment_id: ENV_ID,
    boot_id: BOOT_ID,
    window: {
      start_us: T0,
      duration_ms: 12000,
      warmup_ms: 2000,
      expected_cycles: TOTAL_CYCLES
    },
    metrics,
    samples: invalid
      ? { completed_cycles: 900, skipped_cycles: 300, latency_samples: 900 }
      : { completed_cycles: TOTAL_CYCLES, skipped_cycles: 0, latency_samples: TOTAL_CYCLES },
    assertions,
    evidence: [
      { path: "events.ndjson", sha256: evidenceHash("a1b2c3d4") },
      { path: "config.json", sha256: evidenceHash("b2c3d4e5") },
      { path: "verification.json", sha256: evidenceHash("c3d4e5f6") }
    ],
    verdict_reasons: invalid
      ? ["REQUIRED_SOURCE_MISSING: control telemetry incomplete"]
      : failed
        ? [
            "deadline miss rate 0.08 exceeds 0.01",
            "valid output rate 0.92 is below 0.99"
          ]
        : []
  };
}

function defineRun({
  runId,
  scenarioId,
  mode = "protected",
  dataMode = "live",
  state = "COMPLETED",
  verdict = "PASS",
  variant = "pass",
  created,
  finished
}) {
  const base = CONFIGS[scenarioId];
  const config = mode === "unprotected" ? unprotected(base) : clone(base);
  const run = {
    run_id: runId,
    scenario_id: scenarioId,
    config,
    config_hash: configHash(base.name),
    mode: config.run.mode,
    data_mode: dataMode,
    state,
    verdict,
    created_at: created,
    started_at: created,
    finished_at: state === "RUNNING" ? null : finished,
    updated_at: finished,
    reasons:
      variant === "invalid"
        ? ["REQUIRED_SOURCE_MISSING: control telemetry incomplete"]
        : [],
    stop_requested: false,
    variant
  };
  const events = buildEvents(runId, variant, config);
  EVENTS.set(runId, events);
  run.report = state === "RUNNING" ? null : reportFor(run);
  RUNS.set(runId, run);
  return run;
}

defineRun({
  runId: "0dd32832-499e-451a-89e9-8aeb8b5b7e03",
  scenarioId: "fusion-crash",
  mode: "protected",
  dataMode: "live",
  state: "COMPLETED",
  verdict: "PASS",
  variant: "pass",
  created: "2026-12-05T12:00:00Z",
  finished: "2026-12-05T12:00:14Z"
});
defineRun({
  runId: "a0f46055-de96-4533-a864-9027abd332e6",
  scenarioId: "fusion-crash",
  mode: "protected",
  dataMode: "live",
  state: "COMPLETED",
  verdict: "FAIL",
  variant: "fail",
  created: "2026-12-05T11:56:00Z",
  finished: "2026-12-05T11:56:14Z"
});
defineRun({
  runId: "a05fd108-bd89-40d0-a1f6-92fa4c08138d",
  scenarioId: "fusion-crash",
  mode: "protected",
  dataMode: "live",
  state: "COMPLETED",
  verdict: "INVALID",
  variant: "invalid",
  created: "2026-12-05T11:52:00Z",
  finished: "2026-12-05T11:52:12Z"
});
defineRun({
  runId: "8e942c3c-9e9d-408b-bebd-2682fd2a2e12",
  scenarioId: "fusion-crash",
  mode: "protected",
  dataMode: "replay",
  state: "COMPLETED",
  verdict: "PASS",
  variant: "replay",
  created: "2026-12-05T11:48:00Z",
  finished: "2026-12-05T11:48:14Z"
});
defineRun({
  runId: "7e220e79-3960-446c-9cbd-7f3d8d6fb738",
  scenarioId: "fusion-crash",
  mode: "protected",
  dataMode: "live",
  state: "RUNNING",
  verdict: "NOT_EVALUATED",
  variant: "running",
  created: "2026-12-05T12:02:00Z",
  finished: null
});
defineRun({
  runId: "4d5a3176-7275-4a4b-b75f-21c384be34a9",
  scenarioId: "fusion-crash",
  mode: "protected",
  dataMode: "live",
  state: "COMPLETED",
  verdict: "PASS",
  variant: "pass",
  created: "2026-12-05T11:44:00Z",
  finished: "2026-12-05T11:44:14Z"
});
defineRun({
  runId: "ed6a4950-fcd6-4492-9801-bdb1b4034738",
  scenarioId: "fusion-crash",
  mode: "unprotected",
  dataMode: "live",
  state: "COMPLETED",
  verdict: "PASS",
  variant: "fail",
  created: "2026-12-05T11:40:00Z",
  finished: "2026-12-05T11:40:14Z"
});
defineRun({
  runId: "cf6f7412-0eef-4c9f-82bc-b6b6f37af8bb",
  scenarioId: "fusion-crash",
  mode: "unprotected",
  dataMode: "live",
  state: "COMPLETED",
  verdict: "PASS",
  variant: "fail",
  created: "2026-12-05T11:36:00Z",
  finished: "2026-12-05T11:36:14Z"
});

const COMPARISON_ID = "744784a7-87a5-44a4-b44f-9c81f6392705";
const comparisonRound = (round, protectedId, unprotectedId) => ({
  round,
  protected: {
    run_id: protectedId,
    state: "COMPLETED",
    verdict: "PASS",
    metrics: {
      "control.deadline_miss_rate": round === 1 ? "0.002" : "0.006",
      "control.valid_output_rate": "1",
      "recovery.duration_ms": round === 1 ? "180" : "200",
      "telemetry.required_dropped": 0
    },
    reasons: []
  },
  unprotected: {
    run_id: unprotectedId,
    state: "COMPLETED",
    verdict: "PASS",
    metrics: {
      "control.deadline_miss_rate": round === 1 ? "0.04" : "0.06",
      "control.valid_output_rate": "0.96",
      "recovery.duration_ms": null,
      "telemetry.required_dropped": 0
    },
    reasons: []
  },
  comparison: {
    metrics: {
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
        protected: null,
        unprotected: null,
        delta: null,
        direction: "lower",
        better: null
      },
      "telemetry.required_dropped": {
        metric: "telemetry.required_dropped",
        protected: "0",
        unprotected: "0",
        delta: "0",
        direction: "lower",
        better: "equal"
      }
    }
  }
});

const COMPARISON = {
  comparison_id: COMPARISON_ID,
  state: "COMPLETED",
  overall_verdict: "PASS",
  scenario_id: "fusion-crash",
  rounds_requested: 2,
  run_ids: [
    "0dd32832-499e-451a-89e9-8aeb8b5b7e03",
    "ed6a4950-fcd6-4492-9801-bdb1b4034738",
    "4d5a3176-7275-4a4b-b75f-21c384be34a9",
    "cf6f7412-0eef-4c9f-82bc-b6b6f37af8bb"
  ],
  error: null,
  started_at: "2026-12-05T12:10:00Z",
  finished_at: "2026-12-05T12:14:00Z",
  config_hash: configHash("fusion-crash"),
  rounds: 2,
  round_rows: [
    comparisonRound(
      1,
      "0dd32832-499e-451a-89e9-8aeb8b5b7e03",
      "ed6a4950-fcd6-4492-9801-bdb1b4034738"
    ),
    comparisonRound(
      2,
      "4d5a3176-7275-4a4b-b75f-21c384be34a9",
      "cf6f7412-0eef-4c9f-82bc-b6b6f37af8bb"
    )
  ],
  aggregates: {
    protected: {
      config_hash: configHash("fusion-crash"),
      mode: "protected",
      runs: 2,
      run_ids: [
        "0dd32832-499e-451a-89e9-8aeb8b5b7e03",
        "4d5a3176-7275-4a4b-b75f-21c384be34a9"
      ],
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
      config_hash: configHash("fusion-crash"),
      mode: "unprotected",
      runs: 2,
      run_ids: [
        "ed6a4950-fcd6-4492-9801-bdb1b4034738",
        "cf6f7412-0eef-4c9f-82bc-b6b6f37af8bb"
      ],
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
  comparison_hash: "9d".repeat(32),
  members: {
    config_hash: configHash("fusion-crash"),
    protected: [
      "0dd32832-499e-451a-89e9-8aeb8b5b7e03",
      "4d5a3176-7275-4a4b-b75f-21c384be34a9"
    ],
    unprotected: [
      "ed6a4950-fcd6-4492-9801-bdb1b4034738",
      "cf6f7412-0eef-4c9f-82bc-b6b6f37af8bb"
    ]
  }
};

function targetHealth() {
  return {
    configured: true,
    state: targetState,
    transport: "mock-ssh-tcp-forward",
    last_error: targetState === "CONNECTED" ? null : "mock target offline",
    build_id: "mock-build-00000000"
  };
}

function mockIntegrity(run) {
  const events = EVENTS.get(run.run_id) ?? [];
  const complete = run.state === "COMPLETED";
  return {
    schema_version: 1,
    kind: "run-integrity",
    generated_at: new Date().toISOString(),
    run_id: run.run_id,
    data_mode: run.data_mode,
    live: run.data_mode === "live",
    verification_scope: run.data_mode === "live" ? "LIVE_QNX" : "REPLAY",
    status: complete ? "COMPLETE" : "INCOMPLETE",
    complete,
    verifier: {
      name: "resiliencelab.evidence (HOST_ONLY mock)",
      host_version: "mock-1",
      report_schema_version: 1,
      event_schema_version: 1
    },
    run: {
      state: run.state,
      verdict: run.verdict,
      terminal: run.state !== "RUNNING",
      finished_at: run.finished_at
    },
    events: {
      count: events.length,
      recorded_count: events.length,
      bytes: events.reduce((sum, event) => sum + JSON.stringify(event).length, 0),
      recorded_bytes: events.reduce((sum, event) => sum + JSON.stringify(event).length, 0),
      sha256: evidenceHash("e1f2a3b4"),
      recorded_sha256: evidenceHash("e1f2a3b4"),
      sha256_matches: true,
      path: "events.ndjson"
    },
    sequence: {
      gaps: [],
      gap_count: 0,
      missing_total: 0,
      duplicates: [],
      duplicate_total: 0,
      sources: []
    },
    dropped_records: {
      total: 0,
      notification_total: 0,
      source_summary_total: 0,
      notifications: [],
      sources: []
    },
    truncated: !complete,
    incomplete: !complete,
    warnings: complete
      ? []
      : [{ code: "RUN_NOT_TERMINAL", message: `mock run state is ${run.state}` }],
    parse_errors: [],
    report: {
      available: run.report !== null,
      state: run.report ? "COMPLETED" : null,
      verdict: run.report ? run.verdict : null,
      sha256: evidenceHash("aa11bb22"),
      sha256_matches: true
    }
  };
}

function mockCausality(run) {
  const events = EVENTS.get(run.run_id) ?? [];
  const start = events.find((event) => event.kind === "RUN_START");
  const expected = start?.data?.expected_sources ?? ["sensor", "fusion", "control", "supervisor"];
  const services = expected.map((name) => ({
    node_id: `service:${name}`,
    kind: "service",
    label: name,
    service: name,
    generation: null,
    event_ids: [],
    attributes: {}
  }));
  const nodes = [...services];
  const edges = [];
  const fault = events.find((event) => event.kind === "FAULT_APPLIED");
  if (fault) {
    nodes.push({
      node_id: "fault:1",
      kind: "fault_event",
      label: "FAULT_APPLIED",
      service: null,
      generation: null,
      event_ids: [fault.event_id],
      attributes: { mock: true }
    });
    const target = `service:${fault.data.target ?? "fusion"}`;
    if (services.some((node) => node.node_id === target)) {
      edges.push({
        edge_id: "mock-edge-confirmed",
        source: "fault:1",
        target,
        relation: "observed_propagation",
        basis: "confirmed",
        confidence: 1,
        rule: "mock",
        rationale: "HOST_ONLY mock edge; not QNX evidence.",
        evidence: [
          {
            event_id: fault.event_id,
            seq: fault.seq,
            source_id: fault.source_id,
            kind: fault.kind,
            mono_us: fault.mono_us
          }
        ]
      });
    }
  }
  return {
    schema_version: 1,
    kind: "run-causality",
    generated_at: new Date().toISOString(),
    run_id: run.run_id,
    data_mode: run.data_mode,
    provenance: {
      run_id: run.run_id,
      data_mode: run.data_mode,
      live: run.data_mode === "live",
      verification_scope: run.data_mode === "live" ? "LIVE_QNX" : "REPLAY",
      labels: [run.data_mode === "live" ? "LIVE_QNX" : "REPLAY", "HOST_ONLY MOCK"],
      host_version: "mock-1"
    },
    report: { available: run.report !== null, sha256: evidenceHash("aa11bb22") },
    events: { count: events.length, bytes: 0 },
    graph: {
      schema_version: 1,
      run_id: run.run_id,
      integrity: run.state === "COMPLETED" ? "complete" : "incomplete",
      mode: run.mode,
      summary: {
        node_count: nodes.length,
        edge_count: edges.length,
        warning_count: 0,
        counts_by_kind: { service: services.length, fault_event: fault ? 1 : 0 },
        counts_by_relation: { observed_propagation: edges.length },
        counts_by_basis: { confirmed: edges.length }
      },
      nodes,
      edges,
      warnings: []
    }
  };
}

function mockDiagnosis(run) {
  return {
    schema_version: 1,
    kind: "run-diagnosis",
    generated_at: new Date().toISOString(),
    run_id: run.run_id,
    data_mode: run.data_mode,
    provider: {
      configured: false,
      external_enabled: false,
      provenance: "rule_based"
    },
    diagnosis: {
      provenance: "rule_based",
      probable_root_cause: "HOST_ONLY mock diagnosis; this is synthetic test data.",
      supporting_evidence: [],
      affected_components: ["fusion"],
      recovery_explanation: "HOST_ONLY mock; no QNX recovery is claimed.",
      confidence: { level: "low", score: 0.2 },
      recommended_actions: ["Use the real host API for a real diagnosis."],
      uncertainty: ["Every value here is synthetic mock data."],
      limitations: ["HOST_ONLY mock server."],
      provider_error: null
    },
    report: { available: run.report !== null, sha256: evidenceHash("aa11bb22") }
  };
}

function mockCapabilities() {
  return {
    schema_version: 1,
    generated_at: new Date().toISOString(),
    data_mode: "live",
    live: true,
    capabilities: [
      {
        id: "kernel_trace",
        label: "Kernel trace",
        status: "unsupported",
        reason: "tracelogger requires privilege not available to the runner account",
        detail: "HOST_ONLY mock: no kernel trace is generated."
      },
      {
        id: "ham",
        label: "HAM recovery backend",
        status: "unsupported",
        reason: "HAM is not present in the target SDK or guest image"
      },
      {
        id: "cpu_load",
        label: "CPU load experiment",
        status: "disabled",
        reason: "HOST_ONLY mock does not serve optional experiment entries"
      },
      {
        id: "sensor_fault",
        label: "Sensor fault experiment",
        status: "disabled",
        reason: "HOST_ONLY mock does not serve optional experiment entries"
      },
      {
        id: "ai_llm",
        label: "AI/LLM diagnosis",
        status: "disabled",
        reason: "no external diagnosis provider is configured; diagnoses are rule_based"
      },
      {
        id: "resource_manager",
        label: "Resource manager device",
        status: "disabled",
        reason: "HOST_ONLY mock has no resource-manager device"
      },
      {
        id: "multi_target",
        label: "Multi-target execution",
        status: "disabled",
        reason: "HOST_ONLY mock owns one target at a time"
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
          reason: "HOST_ONLY mock supervisor"
        },
        {
          id: "ham",
          label: "HAM",
          status: "unsupported",
          active: false,
          reason: "HAM is not present in the target SDK or guest image"
        }
      ]
    },
    diagnosis: { provider: "rule_based", external_enabled: false }
  };
}


function publicRun(run) {
  const events = EVENTS.get(run.run_id) ?? [];
  return {
    run_id: run.run_id,
    state: run.state,
    verdict: run.verdict,
    mode: run.mode,
    data_mode: run.data_mode,
    scenario_id: run.scenario_id,
    config_hash: run.config_hash,
    created_at: run.created_at,
    updated_at: run.updated_at,
    started_at: run.started_at,
    finished_at: run.finished_at,
    reasons: run.reasons,
    stop_requested: run.stop_requested,
    target: targetHealth(),
    events: {
      count: events.length,
      bytes: events.reduce((sum, event) => sum + JSON.stringify(event).length, 0),
      sha256: evidenceHash("e1f2a3b4"),
      raw_sha256: evidenceHash("f1e2d3c4"),
      path: "events.ndjson"
    },
    report:
      run.report === null
        ? { available: false }
        : {
            available: true,
            verdict: run.verdict,
            metrics: Object.fromEntries(
              Object.entries(run.report.metrics).map(([key, value]) => [
                key,
                value
              ])
            ),
            json: "report.json",
            html: "report.html",
            sha256: evidenceHash("aa11bb22"),
            html_sha256: evidenceHash("bb22cc33")
          }
  };
}

function sendJson(response, status, body) {
  const text = JSON.stringify(body);
  response.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(text),
    "Cache-Control": "no-store",
    ...corsHeaders(response.req)
  });
  response.end(text);
}

function sendError(response, status, code, message, retryable) {
  sendJson(response, status, { error: { code, message, retryable } });
}

function corsHeaders(request) {
  const origin = request.headers.origin;
  if (
    origin === "http://127.0.0.1:5173" ||
    origin === "http://localhost:5173"
  ) {
    return {
      "Access-Control-Allow-Origin": origin,
      Vary: "Origin",
      "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type, Last-Event-ID"
    };
  }
  return {};
}

function readJson(request) {
  return new Promise((resolvePromise) => {
    let body = "";
    request.on("data", (chunk) => {
      body += chunk;
      if (body.length > 1_000_000) {
        request.destroy();
      }
    });
    request.on("end", () => {
      if (!body) {
        resolvePromise({});
        return;
      }
      try {
        resolvePromise(JSON.parse(body));
      } catch {
        resolvePromise({});
      }
    });
  });
}


function writeRunEvent(response, entry) {
  response.write(
    `id: ${entry.cursor}\nevent: run_event\ndata: ${JSON.stringify(entry.event)}\n\n`
  );
}

function writeRunState(response, run) {
  response.write(
    `event: state\ndata: ${JSON.stringify({
      run_id: run.run_id,
      state: run.state,
      verdict: run.verdict
    })}\n\n`
  );
}

function writeRunEnd(response, run) {
  response.write(
    `event: end\ndata: ${JSON.stringify({
      run_id: run.run_id,
      state: run.state,
      verdict: run.verdict
    })}\n\n`
  );
}

function stopStreams(run) {
  const streams = activeStreams.get(run.run_id);
  if (!streams) {
    return;
  }
  for (const response of streams) {
    writeRunState(response, run);
    writeRunEnd(response, run);
    response.end();
  }
  activeStreams.delete(run.run_id);
}

function startStream(request, response, run, cursor) {
  response.writeHead(200, {
    "Content-Type": "text/event-stream; charset=utf-8",
    "Cache-Control": "no-cache, no-store",
    Connection: "keep-alive",
    "X-Accel-Buffering": "no",
    ...corsHeaders(request)
  });
  const events = EVENTS.get(run.run_id) ?? [];
  let index = Math.max(0, cursor);
  for (; index < events.length; index += 1) {
    writeRunEvent(response, {
      cursor: index,
      event: events[index]
    });
  }
  writeRunState(response, run);
  if (run.state === "COMPLETED" || run.state === "ABORTED" || run.state === "ERROR") {
    writeRunEnd(response, run);
    response.end();
    return;
  }
  const streams = activeStreams.get(run.run_id) ?? new Set();
  streams.add(response);
  activeStreams.set(run.run_id, streams);
  const timer = setInterval(() => {
    response.write(": keepalive\n\n");
  }, 15_000);
  request.on("close", () => {
    clearInterval(timer);
    streams.delete(response);
    if (streams.size === 0) {
      activeStreams.delete(run.run_id);
    }
  });
}

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon"
};

function serveStatic(response, pathname) {
  const clean = normalize(pathname).replace(/^(\.\.[/\\])+/, "");
  let file = join(DIST, clean);
  if (pathname === "/" || !existsSync(file) || !statSync(file).isFile()) {
    file = join(DIST, "index.html");
  }
  if (!existsSync(file)) {
    sendError(response, 500, "MOCK_DIST_MISSING", `Build the UI first: ${DIST}`, false);
    return;
  }
  const body = readFileSync(file);
  response.writeHead(200, {
    "Content-Type": MIME[extname(file)] ?? "application/octet-stream",
    "Content-Length": body.length,
    "Cache-Control": "no-store"
  });
  response.end(body);
}

const server = createServer(async (request, response) => {
  const url = new URL(request.url ?? "/", `http://127.0.0.1:${PORT}`);
  const pathname = url.pathname;
  if (request.method === "OPTIONS") {
    response.writeHead(204, corsHeaders(request));
    response.end();
    return;
  }

  if (pathname === "/api/v1/health") {
    sendJson(response, 200, {
      host: "resiliencelab (HOST_ONLY mock)",
      version: "mock-1",
      data_mode: "live",
      target: targetHealth(),
      capabilities: ["events", "single_run", "token_auth", "comparisons", "replay", "sse"],
      scenarios: 3,
      mock: true
    });
    return;
  }

  if (pathname === "/api/v1/capabilities") {
    sendJson(response, 200, mockCapabilities());
    return;
  }

  if (pathname === "/api/v1/batches") {
    sendJson(response, 200, {
      schema_version: 1,
      directory: "artifacts/batches",
      count: 0,
      batches: [],
      invalid: []
    });
    return;
  }

  if (pathname === "/api/v1/scenarios") {
    sendJson(response, 200, {
      schema_version: 1,
      scenarios: Object.entries(CONFIGS).map(([id, config]) => ({
        scenario_id: id,
        name: config.name,
        schema_version: 1,
        mode: "protected",
        config_hash: configHash(id),
        source: `experiments/${id}.yaml`,
        config
      }))
    });
    return;
  }

  if (pathname === "/api/v1/runs" && request.method === "GET") {
    const limit = Math.min(100, Math.max(1, Number(url.searchParams.get("limit") ?? "50")));
    const offset = Math.max(0, Number(url.searchParams.get("offset") ?? "0"));
    const rows = [...RUNS.values()]
      .sort((left, right) => right.created_at.localeCompare(left.created_at))
      .map(publicRun);
    sendJson(response, 200, {
      runs: rows.slice(offset, offset + limit),
      limit,
      offset
    });
    return;
  }

  if (pathname === "/api/v1/runs" && request.method === "POST") {
    const body = await readJson(request);
    const scenarioId = typeof body.scenario_id === "string" ? body.scenario_id : "";
    const config = CONFIGS[scenarioId];
    if (!config) {
      sendError(response, 400, "INVALID_REQUEST", "unknown scenario", false);
      return;
    }
    if (targetState !== "CONNECTED") {
      sendError(response, 503, "TARGET_UNAVAILABLE", "mock target is offline", true);
      return;
    }
    if ([...RUNS.values()].some((run) => run.state === "RUNNING")) {
      sendError(response, 409, "RUN_ACTIVE", "another run or comparison owns the target", true);
      return;
    }
    const runId = randomUUID();
    const now = new Date().toISOString();
    const mode = body.mode === "unprotected" ? "unprotected" : "protected";
    const configForRun = mode === "unprotected" ? unprotected(config) : clone(config);
    const run = {
      run_id: runId,
      scenario_id: scenarioId,
      config: configForRun,
      config_hash: configHash(config.name),
      mode,
      data_mode: "live",
      state: "RUNNING",
      verdict: "NOT_EVALUATED",
      created_at: now,
      started_at: now,
      finished_at: null,
      updated_at: now,
      reasons: [],
      stop_requested: false,
      variant: "running",
      report: null
    };
    EVENTS.set(runId, []);
    RUNS.set(runId, run);
    sendJson(response, 202, {
      run_id: runId,
      state: "RUNNING",
      data_mode: "live",
      scenario_id: scenarioId,
      config_hash: run.config_hash,
      links: {
        self: `/api/v1/runs/${runId}`,
        events: `/api/v1/runs/${runId}/events`,
        stream: `/api/v1/runs/${runId}/stream`,
        report: `/api/v1/runs/${runId}/report`
      }
    });
    return;
  }

  const runMatch = pathname.match(/^\/api\/v1\/runs\/([0-9a-f-]+)(?:\/(events|stream|report|report\/export|integrity|causality|diagnosis|stop))?$/);
  if (runMatch) {
    const run = RUNS.get(runMatch[1]);
    if (!run) {
      sendError(response, 404, "NOT_FOUND", "run was not found", false);
      return;
    }
    const suffix = runMatch[2] ?? "";
    if (!suffix && request.method === "GET") {
      sendJson(response, 200, publicRun(run));
      return;
    }
    if (suffix === "integrity") {
      sendJson(response, 200, mockIntegrity(run));
      return;
    }
    if (suffix === "causality") {
      sendJson(response, 200, mockCausality(run));
      return;
    }
    if (suffix === "diagnosis") {
      sendJson(response, 200, mockDiagnosis(run));
      return;
    }
    if (suffix === "report/export") {
      if (!run.report) {
        sendError(response, 409, "REPORT_NOT_READY", "report is not available for this run", true);
        return;
      }
      const format = url.searchParams.get("format") ?? "json";
      const provenance = {
        run_id: run.run_id,
        data_mode: run.data_mode,
        live: run.data_mode === "live",
        verification_scope: "HOST_ONLY MOCK",
        labels: ["HOST_ONLY MOCK"],
        host_version: "mock-1"
      };
      if (format === "markdown") {
        const text = [
          "# ResilienceLab experiment report (HOST_ONLY mock)",
          "",
          `- Run: \`${run.run_id}\``,
          "- Provenance: **HOST_ONLY MOCK** (synthetic test data)",
          `- Verdict: **${run.verdict}**`,
          "",
          "This file is generated by the local test mock. It is never QNX evidence.",
          ""
        ].join("\n");
        response.writeHead(200, {
          "Content-Type": "text/markdown; charset=utf-8",
          "Content-Length": Buffer.byteLength(text),
          "Content-Disposition": `attachment; filename="experiment-report-${run.run_id}.md"`,
          ...corsHeaders(request)
        });
        response.end(text);
        return;
      }
      const text = JSON.stringify({
        schema_version: 1,
        kind: "resilience-experiment-report",
        generated_at: new Date().toISOString(),
        run_id: run.run_id,
        provenance,
        report: run.report,
        integrity: mockIntegrity(run),
        causality: mockCausality(run),
        diagnosis: mockDiagnosis(run)
      });
      response.writeHead(200, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": Buffer.byteLength(text),
        "Content-Disposition": `attachment; filename="experiment-report-${run.run_id}.json"`,
        ...corsHeaders(request)
      });
      response.end(text);
      return;
    }
    if (suffix === "events") {
      const cursor = Math.max(0, Number(url.searchParams.get("cursor") ?? "0"));
      const limit = Math.min(500, Math.max(1, Number(url.searchParams.get("limit") ?? "200")));
      const all = EVENTS.get(run.run_id) ?? [];
      const selected = all.slice(cursor, cursor + limit).map((event, index) => ({
        cursor: cursor + index,
        event
      }));
      const next = cursor + selected.length;
      sendJson(response, 200, {
        run_id: run.run_id,
        events: selected,
        next_cursor: next,
        has_more: next < all.length
      });
      return;
    }
    if (suffix === "stream") {
      const header = request.headers["last-event-id"];
      const query = url.searchParams.get("last_event_id");
      const raw = typeof header === "string" ? header : query ?? "0";
      const cursor = Math.max(0, Number.parseInt(raw, 10) || 0);
      startStream(request, response, run, cursor);
      return;
    }
    if (suffix === "report") {
      if (!run.report) {
        sendError(response, 409, "REPORT_NOT_READY", "report is not available for this run", true);
        return;
      }
      const format = url.searchParams.get("format") ?? "json";
      if (format === "html") {
        const text = `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>HOST_ONLY mock report</title></head><body><h1>HOST_ONLY mock report</h1><p>This is synthetic test data, not QNX evidence.</p><p>run <code>${run.run_id}</code></p><p>verdict <strong>${run.verdict}</strong> · data mode <strong>${run.data_mode}</strong></p></body></html>`;
        response.writeHead(200, {
          "Content-Type": "text/html; charset=utf-8",
          "Content-Length": Buffer.byteLength(text),
          "Content-Disposition": `attachment; filename="report-${run.run_id}.html"`,
          ...corsHeaders(request)
        });
        response.end(text);
        return;
      }
      const text = JSON.stringify(run.report);
      response.writeHead(200, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": Buffer.byteLength(text),
        "Content-Disposition": `attachment; filename="report-${run.run_id}.json"`,
        ...corsHeaders(request)
      });
      response.end(text);
      return;
    }
    if (suffix === "stop" && request.method === "POST") {
      run.stop_requested = true;
      if (run.state === "RUNNING") {
        run.state = "ABORTED";
        run.verdict = "NOT_EVALUATED";
        run.finished_at = new Date().toISOString();
        run.updated_at = run.finished_at;
        run.reasons = ["stop requested by host"];
        run.report = reportFor(run);
        stopStreams(run);
      }
      sendJson(response, 200, {
        run_id: run.run_id,
        state: run.state,
        stop_requested: true
      });
      return;
    }
  }

  if (pathname === "/api/v1/comparisons" && request.method === "POST") {
    sendJson(response, 202, {
      comparison_id: COMPARISON_ID,
      state: "COMPLETED",
      rounds: 2,
      scenario_id: "fusion-crash"
    });
    return;
  }
  const comparisonMatch = pathname.match(/^\/api\/v1\/comparisons\/([0-9a-f-]+)$/);
  if (comparisonMatch) {
    if (comparisonMatch[1] !== COMPARISON_ID) {
      sendError(response, 404, "NOT_FOUND", "comparison was not found", false);
      return;
    }
    sendJson(response, 200, COMPARISON);
    return;
  }

  if (pathname === "/__mock/target" && request.method === "POST") {
    const body = await readJson(request);
    const next = body.state ?? url.searchParams.get("state");
    if (next !== "CONNECTED" && next !== "DISCONNECTED") {
      sendError(response, 400, "MOCK_INVALID", "state must be CONNECTED or DISCONNECTED", false);
      return;
    }
    targetState = next;
    sendJson(response, 200, { target: targetHealth() });
    return;
  }
  if (pathname === "/__mock/state") {
    sendJson(response, 200, {
      target: targetHealth(),
      runs: [...RUNS.values()].map((run) => ({
        run_id: run.run_id,
        state: run.state,
        verdict: run.verdict
      }))
    });
    return;
  }

  if (pathname.startsWith("/api/")) {
    sendError(response, 404, "NOT_FOUND", "mock route was not found", false);
    return;
  }

  serveStatic(response, pathname);
});

server.listen(PORT, "127.0.0.1", () => {
  console.log("HOST_ONLY mock server — synthetic test data, never QNX evidence");
  console.log(`Listening on http://127.0.0.1:${PORT}`);
  console.log(`Static dist: ${DIST}`);
  if (!existsSync(join(DIST, "index.html"))) {
    console.warn("WARNING: ui/dist/index.html not found; run `npm run build` first.");
  }
});
