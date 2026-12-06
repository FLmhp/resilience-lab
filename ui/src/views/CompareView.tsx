import { useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type {
  Aggregate,
  Comparison,
  ComparisonRound,
  RoundMember,
  ScenarioSummary
} from "../api/types";
import {
  formatRange,
  formatScalar,
  formatTimestamp,
  shortHash
} from "../format";
import {
  Badge,
  Indicator,
  StateBadge,
  VerdictBadge
} from "../components/Badges";
import { Icon } from "../components/Icon";
import { ApiErrorNotice, Banner } from "../components/Notices";
import {
  EmptyState,
  LoadingState,
  PageHeader,
  Panel,
  TableScroll
} from "../components/Layout";
import { navigate } from "../router";
import { useScenarios } from "../hooks/useScenarios";

const METRIC_ORDER = [
  "control.deadline_miss_rate",
  "control.valid_output_rate",
  "recovery.duration_ms",
  "telemetry.required_dropped"
];

const METRIC_SHORT: Record<string, string> = {
  "control.deadline_miss_rate": "miss rate",
  "control.valid_output_rate": "valid output",
  "recovery.duration_ms": "recovery ms",
  "telemetry.required_dropped": "dropped"
};

function metricValue(member: RoundMember, metric: string): string {
  if (member.metrics === null) {
    return "—";
  }
  return formatScalar(member.metrics[metric]);
}

function aggregateMetric(
  aggregate: Aggregate | null | undefined,
  metric: string
) {
  return aggregate?.metrics[metric] ?? null;
}

function CompareForm({ apiOnline }: { apiOnline: boolean }) {
  const { scenarios, loading, error, reload } = useScenarios(apiOnline);
  const [scenarioId, setScenarioId] = useState<string>("");
  const [rounds, setRounds] = useState(3);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<unknown>(null);

  useEffect(() => {
    if (!scenarioId && scenarios.length > 0) {
      setScenarioId(scenarios[0]?.scenario_id ?? "");
    }
  }, [scenarioId, scenarios]);

  async function start() {
    if (!scenarioId) {
      return;
    }
    setStarting(true);
    setStartError(null);
    try {
      const response = await api.startComparison({ scenario_id: scenarioId, rounds });
      navigate({ name: "compare", comparisonId: response.comparison_id });
    } catch (cause) {
      setStartError(cause);
    } finally {
      setStarting(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Compare"
        sub="Start a protected vs unprotected comparison on the host's single VM, or open an existing comparison id."
      />
      {!apiOnline ? (
        <Banner tone="offline" title="Host API OFFLINE">
          Comparisons cannot be started or loaded.
        </Banner>
      ) : null}
      {error ? <ApiErrorNotice error={error} onRetry={reload} /> : null}
      {loading && scenarios.length === 0 ? (
        <LoadingState label="Loading scenarios…" />
      ) : null}
      <Panel title="New comparison">
        <form
          className="compare-form"
          onSubmit={(event) => {
            event.preventDefault();
            void start();
          }}
        >
          <label className="field">
            <span>Scenario</span>
            <select
              value={scenarioId}
              onChange={(event) => setScenarioId(event.target.value)}
              disabled={!apiOnline || starting}
            >
              <option value="">Choose a scenario</option>
              {scenarios.map((scenario: ScenarioSummary) => (
                <option value={scenario.scenario_id} key={scenario.scenario_id}>
                  {scenario.name}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Rounds</span>
            <input
              type="number"
              min={1}
              max={10}
              value={rounds}
              onChange={(event) => setRounds(Number(event.target.value))}
              disabled={!apiOnline || starting}
            />
          </label>
          <button
            type="submit"
            className="button button--primary"
            disabled={!apiOnline || !scenarioId || starting}
          >
            <Icon name="arrow" size={14} />{" "}
            {starting ? "Starting…" : "Start comparison"}
          </button>
        </form>
        <p className="muted small">
          The host runs each member serially and reports per-round raw values,
          medians and ranges. The browser never averages percentiles or computes
          a verdict.
        </p>
        {startError ? <ApiErrorNotice error={startError} /> : null}
      </Panel>
      <Panel title="Open an existing comparison">
        <p className="muted">
          Comparison result pages use the id printed by the host:{" "}
          <code>#/compare/&lt;comparison_id&gt;</code>.
        </p>
      </Panel>
    </>
  );
}

function RoundTable({ rounds }: { rounds: ComparisonRound[] }) {
  return (
    <TableScroll label="Per-round comparison values">
      <table className="data-table compare-rounds">
        <thead>
          <tr>
            <th scope="col" rowSpan={2}>
              round
            </th>
            <th scope="colgroup" colSpan={7}>
              protected
            </th>
            <th scope="colgroup" colSpan={7}>
              unprotected
            </th>
          </tr>
          <tr>
            <th scope="col">run</th>
            <th scope="col">state</th>
            <th scope="col">verdict</th>
            {METRIC_ORDER.map((metric) => (
              <th scope="col" key={`p-${metric}`}>
                {METRIC_SHORT[metric] ?? metric}
              </th>
            ))}
            <th scope="col">run</th>
            <th scope="col">state</th>
            <th scope="col">verdict</th>
            {METRIC_ORDER.map((metric) => (
              <th scope="col" key={`u-${metric}`}>
                {METRIC_SHORT[metric] ?? metric}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rounds.map((round) => (
            <tr key={round.round}>
              <th scope="row" className="mono">
                {round.round}
              </th>
              <td className="mono">
                <a className="row-link" href={`#/runs/${round.protected.run_id}`}>
                  {round.protected.run_id.slice(0, 8)}…
                </a>
              </td>
              <td>
                <StateBadge state={round.protected.state} />
              </td>
              <td>
                <VerdictBadge verdict={round.protected.verdict} />
              </td>
              {METRIC_ORDER.map((metric) => (
                <td className="mono" key={`p-${round.round}-${metric}`}>
                  {metricValue(round.protected, metric)}
                </td>
              ))}
              <td className="mono">
                <a className="row-link" href={`#/runs/${round.unprotected.run_id}`}>
                  {round.unprotected.run_id.slice(0, 8)}…
                </a>
              </td>
              <td>
                <StateBadge state={round.unprotected.state} />
              </td>
              <td>
                <VerdictBadge verdict={round.unprotected.verdict} />
              </td>
              {METRIC_ORDER.map((metric) => (
                <td className="mono" key={`u-${round.round}-${metric}`}>
                  {metricValue(round.unprotected, metric)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </TableScroll>
  );
}

function AggregateTable({ comparison }: { comparison: Comparison }) {
  const protectedAgg = comparison.aggregates?.protected;
  const unprotectedAgg = comparison.aggregates?.unprotected;
  return (
    <TableScroll label="Cross-round medians and ranges">
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">metric</th>
            <th scope="col">protected median</th>
            <th scope="col">protected range</th>
            <th scope="col">n / missing</th>
            <th scope="col">unprotected median</th>
            <th scope="col">unprotected range</th>
            <th scope="col">n / missing</th>
          </tr>
        </thead>
        <tbody>
          {METRIC_ORDER.map((metric) => {
            const left = aggregateMetric(protectedAgg, metric);
            const right = aggregateMetric(unprotectedAgg, metric);
            return (
              <tr key={metric}>
                <td>
                  <code>{metric}</code>
                </td>
                <td className="mono">{formatScalar(left?.median)}</td>
                <td className="mono">{formatRange(left?.min, left?.max)}</td>
                <td className="mono">
                  {left ? `${left.n} / ${left.missing}` : "—"}
                </td>
                <td className="mono">{formatScalar(right?.median)}</td>
                <td className="mono">{formatRange(right?.min, right?.max)}</td>
                <td className="mono">
                  {right ? `${right.n} / ${right.missing}` : "—"}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </TableScroll>
  );
}

function PairTable({ comparison }: { comparison: Comparison }) {
  const rows = comparison.round_rows ?? [];
  const last = rows[rows.length - 1];
  const metrics = last?.comparison?.metrics;
  if (!metrics) {
    return (
      <p className="muted">
        The host has not produced a paired comparison for a completed round.
      </p>
    );
  }
  return (
    <TableScroll label="Host pair comparison">
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">metric</th>
            <th scope="col">protected</th>
            <th scope="col">unprotected</th>
            <th scope="col">delta</th>
            <th scope="col">better</th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(metrics).map(([name, entry]) => (
            <tr key={name}>
              <td className="mono">{name}</td>
              <td className="mono">{formatScalar(entry.protected)}</td>
              <td className="mono">{formatScalar(entry.unprotected)}</td>
              <td className="mono">{formatScalar(entry.delta)}</td>
              <td>
                {entry.better ? (
                  <Badge
                    tone={entry.better === "equal" ? "neutral" : "info"}
                    label={entry.better}
                  />
                ) : (
                  <span className="muted">—</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableScroll>
  );
}

export function CompareView({
  comparisonId,
  apiOnline
}: {
  comparisonId: string | null;
  apiOnline: boolean;
}) {
  const [comparison, setComparison] = useState<Comparison | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!comparisonId) {
      return;
    }
    let cancelled = false;
    setLoading(true);
    api
      .comparison(comparisonId)
      .then((value) => {
        if (!cancelled) {
          setComparison(value);
          setError(null);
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
  }, [comparisonId, reload]);

  const inProgress =
    comparison !== null &&
    comparison.state !== "COMPLETED" &&
    comparison.state !== "ERROR";

  useEffect(() => {
    if (!comparisonId || !inProgress || !apiOnline) {
      return;
    }
    let cancelled = false;
    const timer = window.setInterval(() => {
      api
        .comparison(comparisonId)
        .then((value) => {
          if (!cancelled) {
            setComparison(value);
            setError(null);
          }
        })
        .catch(() => {
          /* Keep the last host snapshot; the banner marks progress. */
        });
    }, 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [apiOnline, comparisonId, inProgress]);

  const rounds = useMemo(
    () => comparison?.round_rows ?? [],
    [comparison]
  );

  if (!comparisonId) {
    return <CompareForm apiOnline={apiOnline} />;
  }

  if (comparison === null) {
    return (
      <>
        <PageHeader
          title="Comparison"
          sub={<code className="hash">{comparisonId}</code>}
          actions={
            <a className="button" href="#/compare">
              New comparison
            </a>
          }
        />
        {!apiOnline ? (
          <Banner tone="offline" title="Host API OFFLINE">
            The comparison cannot be loaded.
          </Banner>
        ) : null}
        {loading ? <LoadingState label="Loading comparison…" /> : null}
        {error ? (
          <ApiErrorNotice
            error={error}
            onRetry={() => setReload((value) => value + 1)}
          />
        ) : null}
      </>
    );
  }

  return (
    <>
      <PageHeader
        title={`Comparison: ${comparison.scenario_id}`}
        sub={<code className="hash">{comparison.comparison_id}</code>}
        actions={
          <>
            <a className="button" href="#/compare">
              New comparison
            </a>
            <button
              type="button"
              className="button"
              onClick={() => setReload((value) => value + 1)}
              disabled={!apiOnline}
            >
              <Icon name="refresh" size={13} /> Refresh
            </button>
          </>
        }
      />

      {!apiOnline ? (
        <Banner tone="offline" title="Host API OFFLINE">
          Showing the last fetched comparison. Progress and verdict are not
          refreshed.
        </Banner>
      ) : null}
      {inProgress ? (
        <Banner
          tone="warn"
          title={`Comparison ${comparison.state}`}
          live
        >
          The host is still running members. No final verdict is claimed.{" "}
          {comparison.run_ids.length > 0
            ? `${comparison.run_ids.length} member runs recorded so far.`
            : "Waiting for the first member."}
        </Banner>
      ) : null}
      {comparison.error ? (
        <Banner tone="error" title="Comparison error">
          <span className="mono">{comparison.error}</span>
        </Banner>
      ) : null}
      {error ? <ApiErrorNotice error={error} /> : null}

      <div className="verdict-panel" data-tone={comparison.overall_verdict.toLowerCase()}>
        <div className="verdict-panel__main">
          <span className="verdict-panel__label">Comparison verdict</span>
          <div className="verdict-panel__value">
            <VerdictBadge
              verdict={comparison.overall_verdict}
              testId="comparison-verdict"
            />
            <span className="verdict-panel__copy">
              {comparison.state === "COMPLETED"
                ? "Aggregated by the host from the member run verdicts."
                : "Provisional host state; members are still running."}
            </span>
          </div>
        </div>
        <div className="verdict-panel__side">
          <Indicator label="State">
            <Badge
              tone={
                comparison.state === "COMPLETED"
                  ? "neutral"
                  : comparison.state === "ERROR"
                    ? "fail"
                    : "info"
              }
              label={comparison.state}
            />
          </Indicator>
          <Indicator label="Rounds requested">
            <Badge tone="neutral" label={String(comparison.rounds_requested)} />
          </Indicator>
          <Indicator label="Members">
            <Badge tone="neutral" label={String(comparison.run_ids.length)} />
          </Indicator>
        </div>
      </div>

      <div className="facts-grid">
        <div>
          <span className="fact__label">Config hash</span>
          <code className="hash" title={comparison.config_hash}>
            {shortHash(comparison.config_hash, 24)}
          </code>
        </div>
        <div>
          <span className="fact__label">Comparison hash</span>
          <code className="hash" title={comparison.comparison_hash}>
            {shortHash(comparison.comparison_hash, 24)}
          </code>
        </div>
        <div>
          <span className="fact__label">Scenario</span>
          <span>{comparison.scenario_id}</span>
        </div>
        <div>
          <span className="fact__label">Started</span>
          <span className="mono">{formatTimestamp(comparison.started_at)}</span>
        </div>
        <div>
          <span className="fact__label">Finished</span>
          <span className="mono">{formatTimestamp(comparison.finished_at)}</span>
        </div>
      </div>

      {rounds.length === 0 ? (
        <EmptyState title="No completed member rounds yet">
          The host publishes per-round values after each member run. The page
          will poll while the comparison is in progress.
        </EmptyState>
      ) : (
        <>
          <Panel
            title="Per-round raw values"
            aside={
              <span className="muted small">
                protected and unprotected side by side · no browser arithmetic
              </span>
            }
          >
            <RoundTable rounds={rounds} />
            <p className="muted small">
              Values are copied from the host. A dash means the host returned no
              value for that member.
            </p>
          </Panel>

          <Panel
            title="Across rounds"
            aside={
              <span className="muted small">
                host median and min–max; percentiles are never averaged
              </span>
            }
          >
            {comparison.aggregates ? (
              <AggregateTable comparison={comparison} />
            ) : (
              <p className="muted">The host has not published aggregates yet.</p>
            )}
            <div className="aggregate-notes">
              <div>
                <span className="fact__label">Protected runs</span>
                <span className="mono">
                  {comparison.aggregates?.protected
                    ? `${comparison.aggregates.protected.runs} rounds · ${comparison.aggregates.protected.config_hash.slice(0, 12)}…`
                    : "—"}
                </span>
              </div>
              <div>
                <span className="fact__label">Unprotected runs</span>
                <span className="mono">
                  {comparison.aggregates?.unprotected
                    ? `${comparison.aggregates.unprotected.runs} rounds · ${comparison.aggregates.unprotected.config_hash.slice(0, 12)}…`
                    : "—"}
                </span>
              </div>
            </div>
          </Panel>

          <Panel
            title="Host pair delta"
            aside={<span className="muted small">last completed round</span>}
          >
            <PairTable comparison={comparison} />
          </Panel>

          <Panel title="Member runs">
            <div className="member-grid">
              <div>
                <h3>Protected</h3>
                <ul className="run-link-list">
                  {rounds.map((round) => (
                    <li key={`protected-${round.round}`}>
                      <a href={`#/runs/${round.protected.run_id}`} className="mono">
                        {round.protected.run_id}
                      </a>{" "}
                      <VerdictBadge verdict={round.protected.verdict} />
                    </li>
                  ))}
                </ul>
              </div>
              <div>
                <h3>Unprotected</h3>
                <ul className="run-link-list">
                  {rounds.map((round) => (
                    <li key={`unprotected-${round.round}`}>
                      <a href={`#/runs/${round.unprotected.run_id}`} className="mono">
                        {round.unprotected.run_id}
                      </a>{" "}
                      <VerdictBadge verdict={round.unprotected.verdict} />
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          </Panel>
        </>
      )}
    </>
  );
}
