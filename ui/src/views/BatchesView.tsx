import { useEffect, useState } from "react";

import { api } from "../api/client";
import type {
  BatchDetail,
  BatchEntry,
  BatchesResponse,
  BatchSummary
} from "../api/types";
import { formatCount, formatScalar, formatTimestamp } from "../format";
import { Badge, DataModeBadge } from "../components/Badges";
import { AggregateBars } from "../components/BatchBars";
import { Icon } from "../components/Icon";
import { ApiErrorNotice, Banner } from "../components/Notices";
import {
  EmptyState,
  LoadingState,
  PageHeader,
  Panel,
  TableScroll
} from "../components/Layout";

const METRICS = [
  "control.deadline_miss_rate",
  "control.valid_output_rate",
  "recovery.duration_ms",
  "telemetry.required_dropped"
];

function BatchRow({
  batch,
  selected,
  onSelect
}: {
  batch: BatchSummary;
  selected: boolean;
  onSelect: () => void;
}) {
  const summary = batch.summary ?? {};
  const verdicts =
    typeof summary.verdicts === "object" && summary.verdicts !== null
      ? (summary.verdicts as Record<string, unknown>)
      : {};
  return (
    <tr className={selected ? "is-selected" : ""}>
      <td className="mono small">
        <button type="button" className="link-button" onClick={onSelect}>
          {batch.batch_id.slice(0, 8)}…
        </button>
      </td>
      <td>{batch.suite ?? "—"}</td>
      <td>
        <DataModeBadge mode={batch.data_mode} />
      </td>
      <td className="mono small">{batch.verification_scope ?? "—"}</td>
      <td className="mono small">
        {Object.entries(verdicts)
          .filter(([, value]) => Number(value) > 0)
          .map(([name, value]) => `${name} ${String(value)}`)
          .join(" · ") || "—"}
      </td>
      <td className="mono small">{batch.exit_code ?? "—"}</td>
      <td className="mono small">{formatTimestamp(batch.started_at)}</td>
      <td>
        {batch.cancelled ? (
          <Badge tone="invalid" label="CANCELLED" />
        ) : (
          <Badge tone="neutral" label="COMPLETED" />
        )}
      </td>
    </tr>
  );
}

function AggregateTable({ entries }: { entries: BatchEntry[] }) {
  return (
    <TableScroll label="Batch metric aggregates">
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">entry</th>
            {METRICS.map((metric) => (
              <th scope="col" key={metric}>
                {metric}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {entries.map((entry) => (
            <tr key={entry.entry_id}>
              <td className="mono small">{entry.entry_id}</td>
              {METRICS.map((metric) => {
                const stats = entry.aggregate?.metrics?.[metric];
                return (
                  <td className="mono small" key={`${entry.entry_id}-${metric}`}>
                    <div>median {formatScalar(stats?.median)}</div>
                    <div className="muted">
                      min {formatScalar(stats?.min)} · max{" "}
                      {formatScalar(stats?.max)} · n {stats?.n ?? "—"}
                    </div>
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </TableScroll>
  );
}

function BaselineTable({ batch }: { batch: BatchDetail }) {
  const baseline = batch.baseline;
  if (!baseline) {
    return (
      <p className="muted">
        This batch has no baseline document. No benchmark delta is computed.
      </p>
    );
  }
  if (baseline.comparable === false) {
    return (
      <Banner tone="warn" title="Batch baseline not comparable">
        The host reported <span className="mono">{baseline.reason ?? "unknown"}</span>.
        No cross-mode delta is shown.
      </Banner>
    );
  }
  const rows = baseline.entries ?? [];
  if (rows.length === 0) {
    return (
      <p className="muted">
        The baseline document contains no per-entry deltas.
      </p>
    );
  }
  return (
    <TableScroll label="Batch baseline deltas">
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">entry</th>
            <th scope="col">metric</th>
            <th scope="col">median delta</th>
            <th scope="col">mean delta</th>
            <th scope="col">p95 delta</th>
          </tr>
        </thead>
        <tbody>
          {rows.flatMap((entry) =>
            Object.entries(entry.metrics ?? {}).map(([metric, delta]) => (
              <tr key={`${entry.entry_id}-${metric}`}>
                <td className="mono small">{entry.entry_id}</td>
                <td className="mono small">{metric}</td>
                <td className="mono small">
                  {formatScalar(delta.delta?.median)}
                </td>
                <td className="mono small">
                  {formatScalar(delta.delta?.mean)}
                </td>
                <td className="mono small">
                  {formatScalar(delta.delta?.p95)}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </TableScroll>
  );
}

function BatchDetailPanel({ batch }: { batch: BatchDetail }) {
  return (
    <>
      <Panel
        title="Batch result"
        aside={
          <span className="indicator-row">
            <DataModeBadge mode={batch.data_mode} />
            <Badge
              tone={batch.exit_code === 0 ? "pass" : "fail"}
              label={`EXIT ${batch.exit_code}`}
            />
            {batch.host_only ? <Badge tone="warn" label="HOST_ONLY" /> : null}
          </span>
        }
      >
        <div className="facts-grid facts-grid--wide">
          <div>
            <span className="fact__label">Batch</span>
            <code className="hash">{batch.batch_id}</code>
          </div>
          <div>
            <span className="fact__label">Suite</span>
            <span className="mono">{batch.suite.name ?? "—"}</span>
          </div>
          <div>
            <span className="fact__label">File</span>
            <span className="mono">{batch.file}</span>
          </div>
          <div>
            <span className="fact__label">Started</span>
            <span className="mono">{formatTimestamp(batch.started_at)}</span>
          </div>
          <div>
            <span className="fact__label">Finished</span>
            <span className="mono">{formatTimestamp(batch.finished_at)}</span>
          </div>
          <div>
            <span className="fact__label">Cancelled</span>
            <span className="mono">{String(batch.cancelled)}</span>
          </div>
        </div>
        {batch.cancel_reason ? (
          <p className="muted small">Cancel reason: {batch.cancel_reason}</p>
        ) : null}
      </Panel>

      <Panel
        title="Entries"
        aside={<DataModeBadge mode={batch.data_mode} />}
      >
        <TableScroll label="Batch entries">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">entry</th>
                <th scope="col">scenario</th>
                <th scope="col">mode</th>
                <th scope="col">verdict</th>
                <th scope="col">expectation</th>
                <th scope="col">rounds</th>
              </tr>
            </thead>
            <tbody>
              {batch.entries.map((entry) => (
                <tr key={entry.entry_id}>
                  <td className="mono small">{entry.entry_id}</td>
                  <td className="mono small">{entry.scenario_id}</td>
                  <td className="mono small">{entry.mode}</td>
                  <td>
                    <Badge
                      tone={
                        entry.verdict === "PASS"
                          ? "pass"
                          : entry.verdict === "FAIL"
                            ? "fail"
                            : entry.verdict === "INVALID"
                              ? "invalid"
                              : "neutral"
                      }
                      label={String(entry.verdict)}
                    />
                  </td>
                  <td>
                    {entry.expectation_met === null ||
                    entry.expectation_met === undefined ? (
                      <span className="muted">—</span>
                    ) : (
                      <Badge
                        tone={entry.expectation_met ? "pass" : "fail"}
                        label={entry.expectation_met ? "MET" : "NOT MET"}
                      />
                    )}
                  </td>
                  <td className="mono small">{entry.rounds ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableScroll>
      </Panel>

      <AggregateBars entries={batch.entries} dataMode={batch.data_mode} />

      <Panel
        title="Benchmark comparison"
        aside={<DataModeBadge mode={batch.data_mode} />}
      >
        <BaselineTable batch={batch} />
      </Panel>

      <Panel
        title="Aggregate table"
        aside={<DataModeBadge mode={batch.data_mode} />}
      >
        <AggregateTable entries={batch.entries} />
      </Panel>
    </>
  );
}

export function BatchesView({ apiOnline }: { apiOnline: boolean }) {
  const [batches, setBatches] = useState<BatchesResponse | null>(null);
  const [listError, setListError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [reload, setReload] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<BatchDetail | null>(null);
  const [detailError, setDetailError] = useState<unknown>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  useEffect(() => {
    if (!apiOnline) {
      return;
    }
    let cancelled = false;
    setLoading(true);
    setListError(null);
    api
      .batches()
      .then((response) => {
        if (cancelled) {
          return;
        }
        setBatches(response);
        setSelectedId((current) => {
          if (current && response.batches.some((item) => item.batch_id === current)) {
            return current;
          }
          return response.batches[0]?.batch_id ?? null;
        });
      })
      .catch((cause: unknown) => {
        if (!cancelled) {
          setListError(cause);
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

  useEffect(() => {
    if (!apiOnline || !selectedId) {
      setDetail(null);
      return;
    }
    let cancelled = false;
    setDetailLoading(true);
    setDetailError(null);
    api
      .batch(selectedId)
      .then((response) => {
        if (!cancelled) {
          setDetail(response);
        }
      })
      .catch((cause: unknown) => {
        if (!cancelled) {
          setDetailError(cause);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setDetailLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [apiOnline, selectedId]);

  return (
    <>
      <PageHeader
        title="Batches"
        sub="Read-only serial batch results from the configured artifacts directory. The dashboard does not start batches and does not recompute verdicts."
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
          Batch results cannot be listed. No cached result is presented as
          current.
        </Banner>
      ) : null}
      {listError ? (
        <ApiErrorNotice error={listError} onRetry={() => setReload((value) => value + 1)} />
      ) : null}
      {loading && batches === null ? (
        <LoadingState label="Reading batch result documents…" />
      ) : null}
      {batches && batches.batches.length === 0 && !loading ? (
        <EmptyState title="No batch results found">
          The host searched <code>{batches.directory}</code> and found no valid
          batch result. This page is read-only; run the batch CLI to create one.
        </EmptyState>
      ) : null}

      {batches && batches.batches.length > 0 ? (
        <Panel
          title="Batch results"
          aside={
            <span className="indicator-row">
              <DataModeBadge
                mode={
                  batches.batches.every((item) => item.data_mode === "live")
                    ? "live"
                    : "replay"
                }
                stale={!apiOnline}
              />
              <span className="mono small">
                {formatCount(batches.count)} files · {batches.directory}
              </span>
            </span>
          }
        >
          <TableScroll label="Batch results">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">batch</th>
                  <th scope="col">suite</th>
                  <th scope="col">data</th>
                  <th scope="col">scope</th>
                  <th scope="col">verdicts</th>
                  <th scope="col">exit</th>
                  <th scope="col">started</th>
                  <th scope="col">state</th>
                </tr>
              </thead>
              <tbody>
                {batches.batches.map((batch) => (
                  <BatchRow
                    key={batch.batch_id}
                    batch={batch}
                    selected={batch.batch_id === selectedId}
                    onSelect={() => setSelectedId(batch.batch_id)}
                  />
                ))}
              </tbody>
            </table>
          </TableScroll>
          {batches.invalid.length > 0 ? (
            <div className="subsection">
              <h3>Invalid result files</h3>
              <ul className="reason-list">
                {batches.invalid.map((item) => (
                  <li key={item.file}>
                    <span className="mono small">{item.file}</span>: {item.reason}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </Panel>
      ) : null}

      {detailError ? <ApiErrorNotice error={detailError} /> : null}
      {detailLoading && detail === null ? (
        <LoadingState label="Loading the selected batch…" />
      ) : null}
      {detail ? <BatchDetailPanel batch={detail} /> : null}
    </>
  );
}
