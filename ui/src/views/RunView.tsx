import { useEffect, useMemo, useReducer, useState } from "react";

import { api } from "../api/client";
import type { EventEntry, RunRecord } from "../api/types";
import type { StreamStatePayload } from "../hooks/useRunStream";
import { TERMINAL_STATES } from "../api/types";
import { buildTimeline } from "../events/timeline";
import {
  formatBytes,
  formatCount,
  formatTimestamp,
  shortHash
} from "../format";
import { Badge, DataModeBadge, Indicator, StateBadge, VerdictBadge } from "../components/Badges";
import {
  CausalityPanel,
  DiagnosisPanels,
  IntegrityBadge,
  IntegrityPanel
} from "../components/AnalysisPanels";
import { EventTable } from "../components/EventTable";
import { Icon } from "../components/Icon";
import { ApiErrorNotice, Banner } from "../components/Notices";
import {
  EmptyState,
  LoadingState,
  PageHeader,
  Panel
} from "../components/Layout";
import { Timeline } from "../components/Timeline";
import { useRunStream } from "../hooks/useRunStream";
import { useRunAnalysis } from "../hooks/useRunAnalysis";
import {
  EMPTY_EVENT_STATE,
  eventsReducer
} from "../state/events";

export function RunView({
  runId,
  apiOnline
}: {
  runId: string;
  apiOnline: boolean;
}) {
  const [run, setRun] = useState<RunRecord | null>(null);
  const [runError, setRunError] = useState<unknown>(null);
  const [eventsError, setEventsError] = useState<unknown>(null);
  const [events, dispatch] = useReducer(eventsReducer, EMPTY_EVENT_STATE);
  const [streamEnabled, setStreamEnabled] = useState(false);
  const [reload, setReload] = useState(0);
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState<unknown>(null);
  const [stopRequested, setStopRequested] = useState(false);

  useEffect(() => {
    let cancelled = false;
    dispatch({ type: "reset" });
    setRun(null);
    setRunError(null);
    setEventsError(null);
    setStreamEnabled(false);
    setStopRequested(false);
    setStopError(null);

    const load = async () => {
      let terminalRecord = false;
      try {
        const record = await api.run(runId);
        terminalRecord = TERMINAL_STATES[record.state] === true;
        if (!cancelled) {
          setRun(record);
        }
      } catch (cause) {
        if (!cancelled) {
          setRunError(cause);
          setEventsError(cause);
        }
        return;
      }

      try {
        let cursor = 0;
        let truncated = false;
        const items: EventEntry[] = [];
        for (let page = 0; page < 20; page += 1) {
          const slice = await api.events(runId, cursor, 500);
          items.push(...slice.events);
          cursor = slice.next_cursor;
          if (!slice.has_more) {
            break;
          }
          if (items.length >= 10_000) {
            truncated = true;
            break;
          }
        }
        if (!cancelled) {
          dispatch({
            type: "load",
            items,
            cursor,
            truncated
          });
          setStreamEnabled(!terminalRecord);
        }
      } catch (cause) {
        if (!cancelled) {
          setEventsError(cause);
        }
      }
    };

    void load();
    return () => {
      cancelled = true;
    };
  }, [runId, reload]);

  const onStreamState = (payload: StreamStatePayload) => {
    setRun((previous) =>
      previous
        ? {
            ...previous,
            state: payload.state,
            verdict: payload.verdict ?? previous.verdict
          }
        : previous
    );
  };

  const stream = useRunStream(runId, events.lastCursor, streamEnabled && apiOnline, {
    onEvent: (event, cursor) => {
      dispatch({ type: "add", item: { cursor, event }, cursor });
    },
    onState: onStreamState,
    onEnd: (payload) => {
      onStreamState(payload);
      setStreamEnabled(false);
      api
        .run(runId)
        .then((record) => setRun(record))
        .catch(() => {
          /* The explicit reload button remains available. */
        });
    }
  });

  useEffect(() => {
    if (!run || TERMINAL_STATES[run.state] === true || !apiOnline) {
      return;
    }
    let cancelled = false;
    const timer = window.setInterval(() => {
      api
        .run(runId)
        .then((record) => {
          if (!cancelled) {
            setRun(record);
          }
        })
        .catch(() => {
          /* Health polling owns the OFFLINE signal. */
        });
    }, 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [apiOnline, run?.state, runId]);

  const timeline = useMemo(
    () => buildTimeline(events.items.map((entry) => entry.event)),
    [events.items]
  );

  const analysis = useRunAnalysis({
    runId,
    apiOnline,
    reportAvailable: run?.report.available ?? false,
    reload
  });

  const requestStop = async () => {
    setStopping(true);
    setStopError(null);
    try {
      await api.stopRun(runId);
      setStopRequested(true);
    } catch (cause) {
      setStopError(cause);
    } finally {
      setStopping(false);
    }
  };

  if (runError !== null && run === null) {
    return (
      <>
        <PageHeader
          title="Run"
          sub={<span className="mono">{runId}</span>}
          actions={
            <button
              type="button"
              className="button"
              onClick={() => setReload((value) => value + 1)}
            >
              <Icon name="refresh" size={13} /> Retry
            </button>
          }
        />
        <ApiErrorNotice
          error={runError}
          onRetry={() => setReload((value) => value + 1)}
        />
      </>
    );
  }

  if (run === null) {
    return (
      <>
        <PageHeader title="Run" sub={<span className="mono">{runId}</span>} />
        <LoadingState label="Loading run and stored events…" />
      </>
    );
  }

  const terminal = TERMINAL_STATES[run.state] === true;
  const isStale = !apiOnline;

  return (
    <>
      <PageHeader
        title={run.scenario_id ?? "Run"}
        sub={
          <span>
            run <code className="hash">{run.run_id}</code>
          </span>
        }
        actions={
          <>
            {terminal ? null : (
              <button
                type="button"
                className="button button--danger"
                onClick={() => void requestStop()}
                disabled={
                  stopping || stopRequested || isStale || run.stop_requested
                }
              >
                <Icon name="stop" size={12} />{" "}
                {stopRequested || run.stop_requested
                  ? "Stop requested"
                  : stopping
                    ? "Stopping…"
                    : "Stop run"}
              </button>
            )}
            <button
              type="button"
              className="button"
              onClick={() => setReload((value) => value + 1)}
            >
              <Icon name="refresh" size={13} /> Reload
            </button>
          </>
        }
      />

      {isStale ? (
        <Banner tone="offline" title="Host API OFFLINE">
          Showing the last received snapshot. The live stream is paused and this
          page does not present retained data as live.
        </Banner>
      ) : null}

      {stream.status === "reconnecting" ? (
        <Banner tone="warn" title="Live stream interrupted" live>
          Reconnecting from cursor <strong>{events.lastCursor}</strong>. Already
          received events are kept; duplicate event_id values are dropped.{" "}
          <button type="button" className="button button--small" onClick={stream.reconnect}>
            Reconnect now
          </button>
        </Banner>
      ) : null}

      {stream.status === "unsupported" ? (
        <Banner tone="error" title="This browser has no EventSource support">
          The event log still shows the host snapshot; refresh manually.
        </Banner>
      ) : null}

      {events.truncated ? (
        <Banner tone="warn" title="Event view truncated at 10,000 events">
          The timeline and log cover the first 10,000 events only. The host keeps
          the full raw NDJSON.
        </Banner>
      ) : null}

      {stopError ? <ApiErrorNotice error={stopError} /> : null}

      <div className="run-status">
        <Indicator label="Run state">
          <StateBadge state={run.state} />
        </Indicator>
        <Indicator label="Verdict">
          <VerdictBadge verdict={run.verdict} />
        </Indicator>
        <Indicator label="Data mode">
          <DataModeBadge mode={run.data_mode} stale={isStale} />
        </Indicator>
        <Indicator label="Data integrity">
          <IntegrityBadge status={analysis.integrity?.status} />
        </Indicator>
        <Indicator label="Policy">
          <Badge tone="neutral" label={run.mode} />
        </Indicator>
        <Indicator label="Stream">
          <Badge
            tone={
              stream.status === "open"
                ? "info"
                : stream.status === "reconnecting"
                  ? "warn"
                  : "neutral"
            }
            label={
              stream.status === "open"
                ? "CONNECTED"
                : stream.status === "reconnecting"
                  ? "RECONNECTING"
                  : stream.status === "ended"
                    ? "ENDED"
                    : stream.status === "disabled"
                      ? isStale
                        ? "PAUSED · OFFLINE"
                        : terminal
                          ? "ENDED"
                          : "WAITING"
                      : stream.status.toUpperCase()
            }
          />
        </Indicator>
      </div>

      <div className="facts-grid">
        <div>
          <span className="fact__label">Config hash</span>
          <code className="hash" title={run.config_hash}>
            {shortHash(run.config_hash, 24)}
          </code>
        </div>
        <div>
          <span className="fact__label">Events</span>
          <span className="mono">
            {formatCount(run.events.count)} · {formatBytes(run.events.bytes)}
          </span>
        </div>
        <div>
          <span className="fact__label">Created</span>
          <span className="mono">{formatTimestamp(run.created_at)}</span>
        </div>
        <div>
          <span className="fact__label">Finished</span>
          <span className="mono">{formatTimestamp(run.finished_at)}</span>
        </div>
        <div>
          <span className="fact__label">Report</span>
          {run.report.available ? (
            <a href={`#/reports/${run.run_id}`} className="row-link">
              open host report
            </a>
          ) : (
            <span className="muted">
              {terminal ? "not available" : "after verification"}
            </span>
          )}
        </div>
      </div>

      {run.reasons.length > 0 ? (
        <Panel title="Host reasons">
          <ul className="reason-list">
            {run.reasons.map((reason, index) => (
              <li key={`${reason}-${index}`} className="mono">
                {reason}
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}

      <IntegrityPanel
        integrity={analysis.integrity}
        error={analysis.integrityError}
        loading={analysis.integrityLoading}
        dataMode={run.data_mode}
        stale={isStale}
      />

      {eventsError ? (
        <ApiErrorNotice
          error={eventsError}
          onRetry={() => setReload((value) => value + 1)}
          retryLabel="Reload events"
        />
      ) : null}

      <Panel
        title="Target timeline"
        aside={
          <span className="muted small">
            real events only · µs axis · no interpolation
          </span>
        }
      >
        <Timeline model={timeline} eventsCount={events.items.length} />
      </Panel>

      {events.items.length === 0 ? (
        <EmptyState
          title={eventsError ? "Events unavailable" : "No events relayed yet"}
        >
          {eventsError
            ? "The host API did not return an event slice. The timeline stays empty instead of drawing a synthetic baseline."
            : "The host has not sent a stored event slice and the live stream has not emitted one. The timeline stays empty instead of drawing a synthetic baseline."}
        </EmptyState>
      ) : (
        <Panel>
          <EventTable events={events.items} startUs={timeline.startUs} />
        </Panel>
      )}

      {run.report.available ? (
        <>
          <CausalityPanel
            causality={analysis.causality}
            error={analysis.causalityError}
            loading={analysis.causalityLoading}
            dataMode={run.data_mode}
            stale={isStale}
          />
          <DiagnosisPanels
            diagnosis={analysis.diagnosis}
            error={analysis.diagnosisError}
            loading={analysis.diagnosisLoading}
            dataMode={run.data_mode}
            stale={isStale}
          />
        </>
      ) : null}

      {run.report.available ? (
        <Panel
          title="Exports"
          aside={<DataModeBadge mode={run.data_mode} stale={isStale} />}
        >
          <div className="link-row">
            <a
              className="button"
              href={api.reportUrl(run.run_id, "json")}
              target="_blank"
              rel="noreferrer"
            >
              Report JSON
            </a>
            <a
              className="button"
              href={api.reportUrl(run.run_id, "html")}
              target="_blank"
              rel="noreferrer"
            >
              Report HTML
            </a>
            <a
              className="button button--primary"
              href={api.exportReportUrl(run.run_id, "json")}
              target="_blank"
              rel="noreferrer"
            >
              Export experiment report (JSON)
            </a>
            <a
              className="button"
              href={api.exportReportUrl(run.run_id, "markdown")}
              target="_blank"
              rel="noreferrer"
            >
              Export Markdown
            </a>
          </div>
          <p className="muted small">
            Host-built files include provenance labels, integrity, the fault
            dependency graph and the advisory diagnosis. The browser does not
            rebuild the report or the verdict.
          </p>
        </Panel>
      ) : null}

      {stopRequested ? (
        <p className="muted small" role="status">
          Stop requested. The supervisor owns cleanup; this page will show the
          terminal state when the host confirms it.
        </p>
      ) : null}

    </>
  );
}
