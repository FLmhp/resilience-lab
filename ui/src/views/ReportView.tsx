import { useEffect, useState } from "react";

import { api, ApiError } from "../api/client";
import type { Report, ReportAssertion, RunRecord } from "../api/types";
import {
  formatCount,
  formatMicros,
  formatScalar,
  formatTimestamp,
  shortHash
} from "../format";
import {
  AssertionStatusBadge,
  Badge,
  DataModeBadge,
  Indicator,
  StateBadge,
  VerdictBadge
} from "../components/Badges";
import { Icon } from "../components/Icon";
import { ApiErrorNotice, Banner } from "../components/Notices";
import {
  LoadingState,
  PageHeader,
  Panel,
  TableScroll
} from "../components/Layout";

const METRIC_LABELS: Record<string, string> = {
  "control.deadline_miss_rate": "Deadline miss rate",
  "control.valid_output_rate": "Valid output rate",
  "recovery.duration_ms": "Recovery duration",
  "telemetry.required_dropped": "Required telemetry dropped"
};

const METRIC_UNITS: Record<string, string> = {
  "recovery.duration_ms": "ms",
  "telemetry.required_dropped": "events"
};

function verdictCopy(report: Report): string {
  const advisory = report.mode === "unprotected" &&
    report.assertions.some((assertion) => assertion.status === "FAIL");
  switch (report.verdict) {
    case "PASS":
      return advisory
        ? "The host evaluated complete evidence. Failed protected-only targets are recorded as advisory in unprotected mode; the host verdict is PASS."
        : "The host evaluated complete evidence and every assertion passed.";
    case "FAIL":
      return "The host evaluated complete evidence and at least one assertion failed. This is a real failed experiment, not a green result.";
    case "INVALID":
      return "The host could not evaluate this run from complete, valid evidence. Missing values are not treated as zero.";
    case "NOT_EVALUATED":
      return "The host did not evaluate this run. It is not a pass.";
  }
}

function assertionAdvisory(report: Report, assertion: ReportAssertion): boolean {
  return report.mode === "unprotected" && assertion.status === "FAIL";
}

export function ReportView({
  runId,
  apiOnline
}: {
  runId: string;
  apiOnline: boolean;
}) {
  const [report, setReport] = useState<Report | null>(null);
  const [run, setRun] = useState<RunRecord | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [runError, setRunError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    setRunError(null);
    void Promise.allSettled([api.run(runId), api.report(runId)]).then(
      ([runResult, reportResult]) => {
        if (cancelled) {
          return;
        }
        if (runResult.status === "fulfilled") {
          setRun(runResult.value);
        } else {
          setRunError(runResult.reason);
        }
        if (reportResult.status === "fulfilled") {
          setReport(reportResult.value);
        } else {
          setReport(null);
          setError(reportResult.reason);
        }
        setLoading(false);
      }
    );
    return () => {
      cancelled = true;
    };
  }, [runId, reload]);

  const notReady = error instanceof ApiError && error.code === "REPORT_NOT_READY";

  if (loading && report === null) {
    return (
      <>
        <PageHeader title="Run report" sub={<span className="mono">{runId}</span>} />
        <LoadingState label="Loading the host-computed report…" />
      </>
    );
  }

  if (report === null) {
    return (
      <>
        <PageHeader
          title="Run report"
          sub={<span className="mono">{runId}</span>}
          actions={
            <>
              <a className="button" href={`#/runs/${runId}`}>
                Back to run
              </a>
              <button
                type="button"
                className="button"
                onClick={() => setReload((value) => value + 1)}
              >
                <Icon name="refresh" size={13} /> Refresh
              </button>
            </>
          }
        />
        {!apiOnline ? (
          <Banner tone="offline" title="Host API OFFLINE">
            The report cannot be fetched. No cached report is shown as current.
          </Banner>
        ) : null}
        {notReady ? (
          <Banner tone="warn" title="Report is not ready">
            The host has not finished verification. Use Refresh when the run
            reaches COMPLETED, ABORTED, or ERROR.
          </Banner>
        ) : null}
        {error ? <ApiErrorNotice error={error} onRetry={() => setReload((value) => value + 1)} /> : null}
      </>
    );
  }

  const stale = !apiOnline;

  return (
    <>
      <PageHeader
        title="Run report"
        sub={
          <span>
            {report.config.name} · run <code className="hash">{report.run_id}</code>
          </span>
        }
        actions={
          <>
            <a className="button" href={`#/runs/${report.run_id}`}>
              Back to run
            </a>
            <button
              type="button"
              className="button"
              onClick={() => setReload((value) => value + 1)}
              disabled={stale}
            >
              <Icon name="refresh" size={13} /> Refresh
            </button>
            <a
              className="button"
              href={api.reportUrl(report.run_id, "json")}
              target="_blank"
              rel="noreferrer"
            >
              JSON
            </a>
            <a
              className="button"
              href={api.reportUrl(report.run_id, "html")}
              target="_blank"
              rel="noreferrer"
            >
              HTML
            </a>
            <a
              className="button button--primary"
              href={api.exportReportUrl(report.run_id, "json")}
              target="_blank"
              rel="noreferrer"
            >
              Export report
            </a>
            <a
              className="button"
              href={api.exportReportUrl(report.run_id, "markdown")}
              target="_blank"
              rel="noreferrer"
            >
              Markdown
            </a>
          </>
        }
      />

      {stale ? (
        <Banner tone="offline" title="Host API OFFLINE">
          This is the last fetched host report, not a live refresh.
        </Banner>
      ) : null}
      {runError && run === null ? (
        <Banner tone="warn" title="Run metadata unavailable">
          The report below is still the host-provided document; data mode could
          not be confirmed from the run record.
        </Banner>
      ) : null}

      <div className="verdict-panel" data-tone={report.verdict.toLowerCase()}>
        <div className="verdict-panel__main">
          <span className="verdict-panel__label">Host verdict</span>
          <div className="verdict-panel__value">
            <VerdictBadge verdict={report.verdict} testId="report-verdict" />
            <span className="verdict-panel__copy">{verdictCopy(report)}</span>
          </div>
        </div>
        <div className="verdict-panel__side">
          <Indicator label="Run state">
            <StateBadge state={report.state} />
          </Indicator>
          <Indicator label="Data mode">
            <DataModeBadge mode={run?.data_mode} stale={stale} />
          </Indicator>
          <Indicator label="Policy">
            <Badge tone="neutral" label={report.mode} />
          </Indicator>
        </div>
      </div>

      <div className="facts-grid">
        <div>
          <span className="fact__label">Config hash</span>
          <code className="hash" title={report.config_hash}>
            {shortHash(report.config_hash, 24)}
          </code>
        </div>
        <div>
          <span className="fact__label">Environment</span>
          <span className="mono">{report.environment_id}</span>
        </div>
        <div>
          <span className="fact__label">Target boot</span>
          <code className="hash" title={report.boot_id}>
            {shortHash(report.boot_id, 18)}
          </code>
        </div>
        <div>
          <span className="fact__label">Report SHA-256</span>
          <code className="hash" title={run?.report.sha256 ?? "not in run record"}>
            {shortHash(run?.report.sha256 ?? null, 24)}
          </code>
        </div>
        <div>
          <span className="fact__label">Finished</span>
          <span className="mono">{formatTimestamp(run?.finished_at)}</span>
        </div>
      </div>

      <Panel
        title="Window and samples"
        aside={
          <span className="muted small">
            Target mono_us; window is fixed by the frozen config
          </span>
        }
      >
        <div className="facts-grid facts-grid--wide">
          <div>
            <span className="fact__label">Window start</span>
            <span className="mono">{formatMicros(report.window.start_us)}</span>
          </div>
          <div>
            <span className="fact__label">Duration</span>
            <span className="mono">{formatCount(report.window.duration_ms)} ms</span>
          </div>
          <div>
            <span className="fact__label">Warmup</span>
            <span className="mono">{formatCount(report.window.warmup_ms)} ms</span>
          </div>
          <div>
            <span className="fact__label">Expected cycles</span>
            <span className="mono">{formatCount(report.window.expected_cycles)}</span>
          </div>
          <div>
            <span className="fact__label">Completed cycles</span>
            <span className="mono">{formatCount(report.samples.completed_cycles)}</span>
          </div>
          <div>
            <span className="fact__label">Skipped cycles</span>
            <span className="mono">{formatCount(report.samples.skipped_cycles)}</span>
          </div>
          <div>
            <span className="fact__label">Latency samples</span>
            <span className="mono">{formatCount(report.samples.latency_samples)}</span>
          </div>
        </div>
      </Panel>

      <Panel
        title="Metrics"
        aside={<span className="muted small">exactly as computed by the host</span>}
      >
        <TableScroll label="Host report metrics">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">metric</th>
                <th scope="col">value</th>
                <th scope="col">note</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(report.metrics).map(([metric, value]) => (
                <tr key={metric}>
                  <td>
                    <code>{metric}</code>
                    <span className="muted small">
                      {" "}
                      · {METRIC_LABELS[metric] ?? metric}
                    </span>
                  </td>
                  <td className="mono">
                    {value === null
                      ? "null (no sample)"
                      : `${formatScalar(value)}${
                          METRIC_UNITS[metric] ? ` ${METRIC_UNITS[metric]}` : ""
                        }`}
                  </td>
                  <td className="muted small">
                    {value === null
                      ? "The host could not compute this value; it is not zero."
                      : "Host value"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableScroll>
      </Panel>

      <Panel
        title="Assertions"
        aside={
          report.mode === "unprotected" ? (
            <Badge
              tone="warn"
              label="UNPROTECTED: FAILED PROTECTED-ONLY TARGETS ARE ADVISORY"
              title="The host keeps the unprotected verdict independent from these expected comparison failures."
            />
          ) : undefined
        }
      >
        <TableScroll label="Host assertions">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">metric</th>
                <th scope="col">op</th>
                <th scope="col">expected</th>
                <th scope="col">actual</th>
                <th scope="col">host status</th>
                <th scope="col">mode note</th>
              </tr>
            </thead>
            <tbody>
              {report.assertions.map((assertion) => (
                <tr key={`${assertion.metric}-${assertion.op}`}>
                  <td className="mono">{assertion.metric}</td>
                  <td className="mono">{assertion.op}</td>
                  <td className="mono">{formatScalar(assertion.expected)}</td>
                  <td className="mono">
                    {assertion.actual === null
                      ? "null (not evaluated)"
                      : formatScalar(assertion.actual)}
                  </td>
                  <td>
                    <AssertionStatusBadge status={assertion.status} />
                  </td>
                  <td>
                    {assertionAdvisory(report, assertion) ? (
                      <span className="advisory-note">
                        <Badge tone="warn" label="ADVISORY" /> expected in
                        unprotected mode; host verdict remains{" "}
                        {report.verdict}.
                      </span>
                    ) : (
                      <span className="muted small">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableScroll>
        {report.mode === "unprotected" ? (
          <p className="muted small">
            Unprotected is the frozen comparison policy. The host records failed
            protected-only targets as advisory; the verdict above is the
            host&apos;s, not a browser calculation.
          </p>
        ) : null}
      </Panel>

      <Panel title="Verdict reasons">
        {report.verdict_reasons.length === 0 ? (
          <p className="muted">The host recorded no verdict reasons.</p>
        ) : (
          <ul className="reason-list">
            {report.verdict_reasons.map((reason, index) => (
              <li key={`${reason}-${index}`} className="mono">
                {reason}
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel
        title="Evidence"
        aside={<span className="muted small">host-local files · SHA-256</span>}
      >
        <TableScroll label="Report evidence files">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">path</th>
                <th scope="col">sha256</th>
              </tr>
            </thead>
            <tbody>
              {report.evidence.map((file) => (
                <tr key={file.path}>
                  <td className="mono">{file.path}</td>
                  <td className="mono hash">{file.sha256}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableScroll>
        <p className="muted small">
          Evidence paths are relative to the host run directory. The API exposes
          their hashes; download the report JSON for the full document. Raw
          evidence is not served as an arbitrary path.
        </p>
      </Panel>
    </>
  );
}
