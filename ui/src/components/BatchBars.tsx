import type { BatchEntry } from "../api/types";
import { formatScalar } from "../format";
import { Badge, DataModeBadge } from "./Badges";
import { Panel } from "./Layout";

const METRIC_ORDER = [
  "control.deadline_miss_rate",
  "control.valid_output_rate",
  "recovery.duration_ms",
  "telemetry.required_dropped"
];

const METRIC_LABELS: Record<string, string> = {
  "control.deadline_miss_rate": "Deadline miss rate",
  "control.valid_output_rate": "Valid output rate",
  "recovery.duration_ms": "Recovery duration (ms)",
  "telemetry.required_dropped": "Required telemetry dropped"
};

function numeric(value: unknown): number | null {
  if (typeof value === "number") {
    return Number.isFinite(value) ? value : null;
  }
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

export function AggregateBars({
  entries,
  dataMode,
  stale = false
}: {
  entries: BatchEntry[];
  dataMode: string;
  stale?: boolean;
}) {
  return (
    <Panel
      title="Metric aggregates"
      aside={
        <span className="indicator-row">
          <DataModeBadge mode={dataMode} stale={stale} />
          <Badge tone="neutral" label="HOST MEDIANS" />
        </span>
      }
    >
      <p className="muted small">
        Bars are proportional within each metric using the host&apos;s reported
        median. Missing values stay blank; the browser never averages samples.
      </p>
      <div className="metric-bars">
        {METRIC_ORDER.map((metric) => {
          const rows = entries.map((entry) => {
            const stats = entry.aggregate?.metrics?.[metric] ?? {};
            return {
              entry,
              value: numeric(stats.median),
              n: stats.n ?? null,
              min: stats.min ?? null,
              max: stats.max ?? null
            };
          });
          const values = rows
            .map((row) => row.value)
            .filter((value): value is number => value !== null);
          const maximum = values.length > 0 ? Math.max(...values.map(Math.abs)) : 0;
          return (
            <section className="metric-bar-section" key={metric}>
              <h3>{METRIC_LABELS[metric] ?? metric}</h3>
              <div className="mono small muted">{metric}</div>
              {values.length === 0 ? (
                <p className="muted small">No host median for this metric.</p>
              ) : (
                <div className="metric-bar-rows">
                  {rows.map((row) => {
                    const percent =
                      row.value === null || maximum === 0
                        ? 0
                        : Math.max(1, (Math.abs(row.value) / maximum) * 100);
                    return (
                      <div className="metric-bar-row" key={row.entry.entry_id}>
                        <span className="metric-bar-label mono small">
                          {row.entry.entry_id}
                        </span>
                        <span className="metric-bar-track" aria-hidden="true">
                          <span
                            className="metric-bar-fill"
                            style={{ width: `${percent}%` }}
                          />
                        </span>
                        <span className="metric-bar-value mono small">
                          {row.value === null ? "—" : formatScalar(row.value)}
                          {row.n !== null ? (
                            <span className="muted"> · n={String(row.n)}</span>
                          ) : null}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          );
        })}
      </div>
    </Panel>
  );
}
