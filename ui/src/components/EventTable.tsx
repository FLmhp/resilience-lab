import { Fragment, useEffect, useMemo, useState } from "react";

import type { RunEvent } from "../api/types";
import {
  formatMicros,
  formatRelativeMicros
} from "../format";
import { Badge } from "./Badges";
import { EmptyState } from "./Layout";
import { TableScroll } from "./Layout";

const PAGE_SIZE = 50;

function dataNumber(event: RunEvent, key: string): number | null {
  const value = event.data[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function dataText(event: RunEvent, key: string): string | null {
  const value = event.data[key];
  return typeof value === "string" ? value : null;
}

function summarize(event: RunEvent): string {
  const generation = dataNumber(event, "generation");
  const service = dataText(event, "service");
  switch (event.kind) {
    case "RUN_START": {
      const mode = dataText(event, "mode") ?? "?";
      const duration = dataNumber(event, "duration_us");
      return `${mode} · ${formatMicros(duration)}`;
    }
    case "RUN_END": {
      const status = dataText(event, "status") ?? "?";
      const cleanup = event.data.cleanup_ok;
      return `${status} · cleanup ${cleanup === true ? "ok" : String(cleanup)}`;
    }
    case "PROCESS_STARTED":
    case "PROCESS_EXITED": {
      const pid = dataNumber(event, "pid");
      const exitStatus = dataNumber(event, "exit_status");
      return [
        service ?? "?",
        generation === null ? "" : `gen ${generation}`,
        pid === null ? "" : `pid ${pid}`,
        exitStatus === null ? "" : `exit ${exitStatus}`
      ]
        .filter(Boolean)
        .join(" · ");
    }
    case "HEARTBEAT":
    case "HEALTH_CHANGED":
      return `${service ?? "?"} · ${dataText(event, "state") ?? "?"}${
        dataText(event, "reason") ? ` · ${dataText(event, "reason")}` : ""
      }`;
    case "FAULT_REQUESTED":
    case "FAULT_APPLIED":
    case "FAULT_CLEARED":
      return `${dataText(event, "type") ?? "fault"} → ${
        dataText(event, "target") ?? "?"
      }`;
    case "IPC_RESULT": {
      const elapsed = dataNumber(event, "elapsed_us");
      const errno = dataNumber(event, "errno");
      return `${dataText(event, "peer") ?? "?"} · ${
        dataText(event, "result") ?? "?"
      } · ${formatMicros(elapsed)}${errno === null ? "" : ` · errno ${errno}`}`;
    }
    case "CONTROL_CYCLE": {
      const index = dataNumber(event, "cycle_index");
      const finish = dataNumber(event, "finish_us");
      const release = dataNumber(event, "release_us");
      const response =
        finish !== null && release !== null && finish >= release
          ? finish - release
          : null;
      const mode = dataText(event, "output_mode") ?? "?";
      return `cycle ${index ?? "?"} · ${mode} · ${formatMicros(response)}`;
    }
    case "CYCLE_SKIPPED": {
      const first = dataNumber(event, "first_cycle_index");
      const count = dataNumber(event, "count");
      return `cycles ${first ?? "?"} +${count ?? "?"} · ${
        dataText(event, "reason") ?? "?"
      }`;
    }
    case "FALLBACK_ENTER":
    case "FALLBACK_EXIT": {
      const cycle = dataNumber(event, "cycle_index");
      return `${service ?? "?"} · ${dataText(event, "reason") ?? "?"}${
        cycle === null ? "" : ` · cycle ${cycle}`
      }`;
    }
    case "RECOVERY_STARTED":
    case "RECOVERY_STABLE":
    case "RECOVERY_FAILED":
      return `${service ?? "?"} · ${
        generation === null ? "?" : `gen ${generation}`
      } · ${dataText(event, "reason") ?? "?"}`;
    case "SOURCE_SUMMARY":
      return `${dataNumber(event, "produced") ?? "?"} produced · ${
        dataNumber(event, "dropped") ?? "?"
      } dropped`;
    case "TELEMETRY_DROPPED":
      return `${dataText(event, "source") ?? "?"} · ${
        dataNumber(event, "count") ?? "?"
      } dropped · ${dataText(event, "reason") ?? "?"}`;
    case "CLEANUP_RESULT":
      return `remaining ${dataNumber(event, "remaining_workloads") ?? "?"} · faults ${
        dataNumber(event, "active_faults") ?? "?"
      } · ${dataText(event, "status") ?? "?"}`;
    default:
      return JSON.stringify(event.data).slice(0, 180);
  }
}

function severityTone(severity: RunEvent["severity"]): "neutral" | "invalid" | "fail" {
  switch (severity) {
    case "ERROR":
      return "fail";
    case "WARN":
      return "invalid";
    default:
      return "neutral";
  }
}

export function EventTable({
  events,
  startUs,
  title = "Event log"
}: {
  events: { cursor: number; event: RunEvent }[];
  startUs: number | null;
  title?: string;
}) {
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("all");
  const [page, setPage] = useState(0);
  const [expanded, setExpanded] = useState<string | null>(null);

  const kinds = useMemo(() => {
    const values = new Set<string>();
    for (const entry of events) {
      values.add(entry.event.kind);
    }
    return [...values].sort();
  }, [events]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return events.filter((entry) => {
      if (kind !== "all" && entry.event.kind !== kind) {
        return false;
      }
      if (!needle) {
        return true;
      }
      const haystack = `${entry.event.kind} ${entry.event.source_id} ${
        entry.event.event_id
      } ${JSON.stringify(entry.event.data)}`.toLowerCase();
      return haystack.includes(needle);
    });
  }, [events, kind, query]);

  useEffect(() => {
    setPage(0);
  }, [kind, query]);

  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, pageCount - 1);
  const start = safePage * PAGE_SIZE;
  const visible = filtered.slice(start, start + PAGE_SIZE);

  return (
    <div className="event-table">
      <div className="event-table__tools">
        <div>
          <h3>{title}</h3>
          <p className="muted small">
            Cursor paging over the host event stream. Duplicate event_id values
            are dropped. Relative time uses mono_us.
          </p>
        </div>
        <div className="event-table__filters">
          <label className="field field--inline">
            <span>Filter text</span>
            <input
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="kind, source, data…"
            />
          </label>
          <label className="field field--inline">
            <span>Kind</span>
            <select value={kind} onChange={(event) => setKind(event.target.value)}>
              <option value="all">All kinds</option>
              {kinds.map((value) => (
                <option value={value} key={value}>
                  {value}
                </option>
              ))}
            </select>
          </label>
        </div>
      </div>

      {filtered.length === 0 ? (
        <EmptyState title="No events match this view">
          {events.length === 0
            ? "The host has not relayed any events for this run yet."
            : "Clear the filter or choose another kind."}
        </EmptyState>
      ) : (
        <>
          <TableScroll label={`${title}, cursor paging`}>
            <table className="data-table" data-testid="event-table">
              <caption className="sr-only">
                {title}: events {start + 1} to{" "}
                {Math.min(start + PAGE_SIZE, filtered.length)} of {filtered.length}
              </caption>
              <thead>
                <tr>
                  <th scope="col">cursor</th>
                  <th scope="col">time (mono_us)</th>
                  <th scope="col">kind</th>
                  <th scope="col">source / gen / seq</th>
                  <th scope="col">severity</th>
                  <th scope="col">data</th>
                </tr>
              </thead>
              <tbody>
                {visible.map((entry) => {
                  const isOpen = expanded === entry.event.event_id;
                  return (
                    <Fragment key={entry.event.event_id}>
                      <tr
                        className="event-row"
                        data-testid="event-row"
                      >
                        <td className="mono">{entry.cursor}</td>
                        <td
                          className="mono"
                          title={`mono_us ${entry.event.mono_us}`}
                        >
                          {formatRelativeMicros(entry.event.mono_us, startUs)}
                        </td>
                        <td>
                          <button
                            type="button"
                            className="link-button"
                            aria-expanded={isOpen}
                            aria-label={`Show raw record for ${entry.event.kind}`}
                            onClick={() =>
                              setExpanded(isOpen ? null : entry.event.event_id)
                            }
                          >
                            {entry.event.kind}
                          </button>
                        </td>
                        <td className="mono">
                          {entry.event.source_id}/{entry.event.generation}/
                          {entry.event.seq}
                        </td>
                        <td>
                          <Badge
                            tone={severityTone(entry.event.severity)}
                            label={entry.event.severity}
                          />
                        </td>
                        <td className="event-row__summary">
                          {summarize(entry.event)}
                        </td>
                      </tr>
                      {isOpen ? (
                        <tr>
                          <td colSpan={6} className="event-row__raw">
                            <pre>{JSON.stringify(entry.event, null, 2)}</pre>
                          </td>
                        </tr>
                      ) : null}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </TableScroll>

          <div className="pager">
            <span className="mono">
              cursor {start}–{Math.min(start + PAGE_SIZE, filtered.length) - 1} of{" "}
              {filtered.length}
            </span>
            <div className="pager__buttons">
              <button
                type="button"
                className="button button--small"
                onClick={() => setPage(Math.max(0, safePage - 1))}
                disabled={safePage <= 0}
              >
                Previous
              </button>
              <span className="mono">
                page {safePage + 1}/{pageCount}
              </span>
              <button
                type="button"
                className="button button--small"
                onClick={() => setPage(Math.min(pageCount - 1, safePage + 1))}
                disabled={safePage >= pageCount - 1}
              >
                Next
              </button>
              <button
                type="button"
                className="button button--small"
                onClick={() => setPage(pageCount - 1)}
                disabled={safePage >= pageCount - 1}
              >
                Latest
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
