import { useEffect, useState } from "react";

import { api } from "../api/client";
import type {
  BenchmarkComparisonMetric,
  BenchmarkConfiguration,
  BenchmarkSample,
  OverheadBenchmark
} from "../api/types";
import { formatScalar, formatTimestamp, shortHash } from "../format";
import { Badge } from "../components/Badges";
import { Icon } from "../components/Icon";
import { ApiErrorNotice, Banner } from "../components/Notices";
import {
  EmptyState,
  LoadingState,
  PageHeader,
  Panel,
  TableScroll
} from "../components/Layout";

const METRIC_ORDER = [
  "control.latency_p50_us",
  "control.latency_p95_us",
  "control.latency_p99_us",
  "control.latency_max_us",
  "control.jitter_abs_p50_us",
  "control.jitter_abs_p95_us",
  "control.jitter_abs_p99_us",
  "control.deadline_miss_rate",
  "control.valid_output_rate",
  "control.expected_cycles",
  "control.completed_cycles",
  "control.skipped_cycles"
];

const METRIC_LABELS: Record<string, string> = {
  "control.latency_p50_us": "Control latency p50",
  "control.latency_p95_us": "Control latency p95",
  "control.latency_p99_us": "Control latency p99",
  "control.latency_max_us": "Control latency max",
  "control.jitter_abs_p50_us": "Control jitter p50 (abs)",
  "control.jitter_abs_p95_us": "Control jitter p95 (abs)",
  "control.jitter_abs_p99_us": "Control jitter p99 (abs)",
  "control.deadline_miss_rate": "Deadline miss rate",
  "control.valid_output_rate": "Valid output rate",
  "control.expected_cycles": "Expected cycles",
  "control.completed_cycles": "Completed cycles",
  "control.skipped_cycles": "Skipped cycles"
};

function orderedSamples(
  samples: Record<string, BenchmarkSample>
): Array<[string, BenchmarkSample]> {
  const known = METRIC_ORDER.filter((name) => name in samples).map(
    (name) => [name, samples[name]!] as [string, BenchmarkSample]
  );
  const extra = Object.entries(samples).filter(
    ([name]) => !METRIC_ORDER.includes(name)
  );
  return [...known, ...extra];
}

function numeric(value: string | number | null | undefined): number | null {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function IntervalBar({ metric }: { metric: BenchmarkComparisonMetric }) {
  const low = numeric(metric.ci95_low);
  const high = numeric(metric.ci95_high);
  const point = numeric(metric.median_difference);
  if (low === null || high === null || point === null) {
    return null;
  }
  const bound = Math.max(Math.abs(low), Math.abs(high), Math.abs(point), 1);
  const position = (value: number) =>
    `${Math.max(0, Math.min(100, ((value + bound) / (2 * bound)) * 100))}%`;
  return (
    <span className="ci-interval" aria-hidden="true">
      <span className="ci-interval__zero" style={{ left: "50%" }} />
      <span
        className="ci-interval__bar"
        style={{
          left: position(low),
          width: `${Math.max(0, ((high - low) / (2 * bound)) * 100)}%`
        }}
      />
      <span className="ci-interval__dot" style={{ left: position(point) }} />
    </span>
  );
}

function conclusionBadge(metric: BenchmarkComparisonMetric) {
  if (metric.distinguishable === true) {
    return <Badge tone="warn" icon="alert" label="DISTINGUISHABLE" />;
  }
  if (metric.distinguishable === false) {
    return <Badge tone="neutral" icon="dash" label="NOT DISTINGUISHABLE" />;
  }
  return <Badge tone="neutral" icon="dash" label="NOT STATED" />;
}

function ConfigurationTable({
  configurations
}: {
  configurations: BenchmarkConfiguration[];
}) {
  return (
    <TableScroll label="Recorded benchmark configuration medians">
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">configuration</th>
            <th scope="col">runs</th>
            <th scope="col">metric</th>
            <th scope="col">n</th>
            <th scope="col">median</th>
            <th scope="col">p95</th>
            <th scope="col">min–max</th>
          </tr>
        </thead>
        <tbody>
          {configurations.map((configuration) => {
            const samples = orderedSamples(configuration.samples);
            return samples.map(([name, sample], index) => (
              <tr key={`${configuration.id}-${name}`}>
                {index === 0 ? (
                  <th
                    scope="rowgroup"
                    rowSpan={samples.length}
                    className="mono small"
                  >
                    {configuration.id}
                  </th>
                ) : null}
                {index === 0 ? (
                  <td rowSpan={samples.length} className="mono small">
                    {formatScalar(configuration.runs_recorded)} recorded ·{" "}
                    {formatScalar(configuration.runs_passed)} PASS
                  </td>
                ) : null}
                <td className="small">{METRIC_LABELS[name] ?? name}</td>
                <td className="mono small">{formatScalar(sample.n)}</td>
                <td className="mono small">{formatScalar(sample.median)}</td>
                <td className="mono small">{formatScalar(sample.p95)}</td>
                <td className="mono small">
                  {formatScalar(sample.min)}–{formatScalar(sample.max)}
                </td>
              </tr>
            ));
          })}
        </tbody>
      </table>
    </TableScroll>
  );
}

export function BenchmarksView({ apiOnline }: { apiOnline: boolean }) {
  const [payload, setPayload] = useState<OverheadBenchmark | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!apiOnline) {
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    api
      .overheadBenchmark()
      .then((response) => {
        if (!cancelled) {
          setPayload(response);
        }
      })
      .catch((cause: unknown) => {
        if (!cancelled) {
          setError(cause);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [apiOnline, reload]);

  return (
    <>
      <PageHeader
        title="Benchmark comparison"
        sub="P1-07 observability overhead, read from the recorded live VM receipt. The host serves the receipt summary; the browser does not recompute medians, intervals or conclusions."
        actions={
          <button
            type="button"
            className="button"
            onClick={() => setReload((value) => value + 1)}
            disabled={!apiOnline || loading}
          >
            <Icon name="refresh" size={13} /> Refresh
          </button>
        }
      />

      {!apiOnline ? (
        <Banner tone="offline" title="Host API OFFLINE">
          The benchmark receipt cannot be refreshed. No interval or conclusion
          is inferred while the host is unreachable.
        </Banner>
      ) : null}
      {error ? (
        <ApiErrorNotice
          error={error}
          onRetry={() => setReload((value) => value + 1)}
        />
      ) : null}
      {loading && payload === null ? (
        <LoadingState label="Reading the recorded P1-07 benchmark receipt…" />
      ) : null}
      {!loading && payload === null && !error ? (
        <EmptyState title="No benchmark receipt">
          The host did not return the P1-07 receipt. Nothing is charted or
          inferred.
        </EmptyState>
      ) : null}

      {payload ? (
        <>
          <Panel
            title="Receipt identity"
            aside={
              <span className="indicator-row">
                <Badge
                  tone={payload.classification === "LIVE_QNX" ? "live" : "neutral"}
                  icon="dot"
                  label={payload.classification ?? "UNCLASSIFIED"}
                />
                <Badge
                  tone={payload.result === "PASS" ? "pass" : "neutral"}
                  label={payload.result ?? "NO RESULT"}
                />
                <Badge tone="info" label="RECORDED RECEIPT" />
              </span>
            }
          >
            <p className="muted small">
              Stored benchmark evidence, not a live run. The numbers below are
              copied from the receipt served by the host; re-running an
              experiment is the only way to produce new evidence.
            </p>
            <div className="facts-grid facts-grid--wide">
              <div>
                <span className="fact__label">Benchmark</span>
                <span className="mono">{payload.benchmark_id}</span>
              </div>
              <div>
                <span className="fact__label">Session</span>
                <span className="mono small">{payload.session ?? "—"}</span>
              </div>
              <div>
                <span className="fact__label">Build</span>
                <span className="mono small" title={payload.build_id ?? undefined}>
                  {payload.build_id ?? "—"}
                </span>
              </div>
              <div>
                <span className="fact__label">Source revision</span>
                <span
                  className="mono small"
                  title={payload.source_revision ?? undefined}
                >
                  {shortHash(payload.source_revision, 12)}
                </span>
              </div>
              <div>
                <span className="fact__label">Rounds</span>
                <span className="mono">
                  {formatScalar(payload.protocol.rounds)}
                </span>
              </div>
              <div>
                <span className="fact__label">Started</span>
                <span className="mono small">
                  {formatTimestamp(payload.started_utc)}
                </span>
              </div>
              <div>
                <span className="fact__label">Finished</span>
                <span className="mono small">
                  {formatTimestamp(payload.finished_utc)}
                </span>
              </div>
              <div>
                <span className="fact__label">Receipt file</span>
                <span className="mono small">{payload.receipt}</span>
              </div>
            </div>
            {Object.keys(payload.protocol.statistics).length > 0 ? (
              <p className="muted small">
                Statistics:{" "}
                <span className="mono">
                  {formatScalar(payload.protocol.statistics.comparison)}
                </span>
              </p>
            ) : null}
          </Panel>

          <Panel
            title="Configuration medians"
            aside={
              <Badge
                tone="neutral"
                label={`${payload.configurations.length} CONFIGURATIONS`}
              />
            }
          >
            <p className="muted small">
              Each cell is a recorded across-run statistic for that
              configuration. The nearest-rank p95 equals the observed maximum at
              n = 8, so the p95 and the upper end of min–max intentionally
              match.
            </p>
            <ConfigurationTable configurations={payload.configurations} />
          </Panel>

          {payload.comparisons.map((group) => (
            <Panel
              key={group.id}
              title={`Bootstrap comparison · ${group.baseline_config} → ${group.treatment_config}`}
              aside={
                <span className="indicator-row">
                  <Badge
                    tone="neutral"
                    label={`${formatScalar(group.baseline_runs)} vs ${formatScalar(
                      group.treatment_runs
                    )} RUNS`}
                  />
                  <Badge tone="info" label="95% BOOTSTRAP CI" />
                </span>
              }
            >
              <TableScroll
                label={`Bootstrap comparison ${group.baseline_config} versus ${group.treatment_config}`}
              >
                <table className="data-table">
                  <thead>
                    <tr>
                      <th scope="col">metric</th>
                      <th scope="col">baseline median</th>
                      <th scope="col">treatment median</th>
                      <th scope="col">delta</th>
                      <th scope="col">95% CI</th>
                      <th scope="col">interval</th>
                      <th scope="col">recorded conclusion</th>
                    </tr>
                  </thead>
                  <tbody>
                    {group.metrics.map((metric) => (
                      <tr key={metric.metric}>
                        <td className="small">
                          {METRIC_LABELS[metric.metric] ?? metric.metric}
                        </td>
                        <td className="mono small">
                          {formatScalar(metric.baseline_median)}
                        </td>
                        <td className="mono small">
                          {formatScalar(metric.treatment_median)}
                        </td>
                        <td className="mono small">
                          {formatScalar(metric.median_difference)}
                        </td>
                        <td className="mono small">
                          [{formatScalar(metric.ci95_low)},{" "}
                          {formatScalar(metric.ci95_high)}]
                        </td>
                        <td>
                          <IntervalBar metric={metric} />
                        </td>
                        <td>
                          {conclusionBadge(metric)}
                          <div className="muted small">{metric.note}</div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </TableScroll>
              <p className="muted small">
                Positive latency deltas mean the treatment was slower. A
                difference is reported only when the bootstrap interval excludes
                zero; the wording above is the receipt&apos;s own.
              </p>
            </Panel>
          ))}

          <Panel
            title="Limits"
            aside={<Badge tone="warn" label="FROM THE RECEIPT" />}
          >
            <ul className="reason-list">
              {payload.limitations.map((item, index) => (
                <li key={`${index}-${item}`}>{item}</li>
              ))}
            </ul>
            <p className="muted small">
              VM timing is not a hard real-time guarantee. This page never turns
              stored intervals into a pass claim for a new run.
            </p>
          </Panel>
        </>
      ) : null}
    </>
  );
}
