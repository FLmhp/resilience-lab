import { useEffect, useState } from "react";

import { api } from "../api/client";
import type { RunRecord } from "../api/types";
import { formatCount, formatTimestamp } from "../format";
import { DataModeBadge, StateBadge, VerdictBadge } from "../components/Badges";
import { ApiErrorNotice, Banner } from "../components/Notices";
import {
  EmptyState,
  LoadingState,
  PageHeader,
  Panel,
  TableScroll
} from "../components/Layout";
import { Icon } from "../components/Icon";

export function RunsView({ apiOnline }: { apiOnline: boolean }) {
  const [runs, setRuns] = useState<RunRecord[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!apiOnline) {
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    api
      .runs(100, 0)
      .then((response) => {
        if (!cancelled) {
          setRuns(response.runs);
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
        title="Runs"
        sub="Stored host runs, newest first. State and verdict are separate host fields; the browser never derives either."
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

      {!apiOnline && runs === null ? (
        <Banner tone="offline" title="Host API OFFLINE">
          Run history cannot be loaded. Start the host API and retry; no cached
          data is presented as live.
        </Banner>
      ) : null}

      {error ? (
        <ApiErrorNotice error={error} onRetry={() => setReload((value) => value + 1)} />
      ) : null}

      {loading && runs === null ? <LoadingState label="Loading runs…" /> : null}

      {runs !== null && runs.length === 0 ? (
        <EmptyState title="No runs stored yet">
          Start an experiment from Scenarios. The host stores each real run
          under <code>artifacts/runs/&lt;uuid&gt;/</code>.
        </EmptyState>
      ) : null}

      {runs !== null && runs.length > 0 ? (
        <Panel
          title={
            <div className="panel-title-row">
              <h2>Run history</h2>
              {!apiOnline ? (
                <span className="muted small">last known snapshot — API OFFLINE</span>
              ) : null}
            </div>
          }
          aside={<span className="mono small">{formatCount(runs.length)} runs</span>}
        >
          <TableScroll label="Stored runs">
            <table className="data-table data-table--runs">
              <thead>
                <tr>
                  <th scope="col">created</th>
                  <th scope="col">scenario</th>
                  <th scope="col">state</th>
                  <th scope="col">verdict</th>
                  <th scope="col">data</th>
                  <th scope="col">policy</th>
                  <th scope="col">events</th>
                  <th scope="col">run_id</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => (
                  <tr key={run.run_id}>
                    <td className="mono" title={run.created_at}>
                      {formatTimestamp(run.created_at)}
                    </td>
                    <td>
                      <a href={`#/runs/${run.run_id}`} className="row-link">
                        {run.scenario_id ?? "—"}
                      </a>
                    </td>
                    <td>
                      <StateBadge state={run.state} />
                    </td>
                    <td>
                      <VerdictBadge verdict={run.verdict} />
                    </td>
                    <td>
                      <DataModeBadge mode={run.data_mode} />
                    </td>
                    <td className="mono">{run.mode}</td>
                    <td className="mono">{formatCount(run.events.count)}</td>
                    <td className="mono run-id-cell" title={run.run_id}>
                      {run.run_id.slice(0, 8)}…
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableScroll>
        </Panel>
      ) : null}
    </>
  );
}
