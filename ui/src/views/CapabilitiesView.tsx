import { useEffect, useState } from "react";

import { api } from "../api/client";
import type {
  CapabilitiesResponse,
  Capability,
  CapabilityStatus
} from "../api/types";
import { Badge, DataModeBadge } from "../components/Badges";
import type { Tone } from "../components/Badges";
import { Icon } from "../components/Icon";
import { ApiErrorNotice, Banner } from "../components/Notices";
import {
  EmptyState,
  LoadingState,
  PageHeader,
  Panel,
  TableScroll
} from "../components/Layout";

function statusTone(status: CapabilityStatus): Tone {
  switch (status) {
    case "enabled":
    case "supported":
      return "pass";
    case "unsupported":
      return "invalid";
    default:
      return "neutral";
  }
}

function statusLabel(status: CapabilityStatus): string {
  switch (status) {
    case "enabled":
      return "ENABLED";
    case "supported":
      return "SUPPORTED (OPTIONAL)";
    case "unsupported":
      return "UNSUPPORTED";
    default:
      return "DISABLED";
  }
}

export function CapabilityStatusBadge({
  status
}: {
  status: CapabilityStatus;
}) {
  return (
    <Badge
      tone={statusTone(status)}
      icon={
        status === "enabled" || status === "supported"
          ? "check"
          : status === "unsupported"
            ? "cross"
            : "dash"
      }
      label={statusLabel(status)}
    />
  );
}

function featureById(
  payload: CapabilitiesResponse | null,
  id: string
): Capability | undefined {
  return payload?.capabilities.find((item) => item.id === id);
}

function OptionalExperimentEntries({
  payload,
  dataMode,
  stale
}: {
  payload: CapabilitiesResponse;
  dataMode: string;
  stale: boolean;
}) {
  const entries = [
    { capability: featureById(payload, "cpu_load"), name: "CPU Load" },
    { capability: featureById(payload, "sensor_fault"), name: "Sensor Fault" }
  ].filter(
    (entry) => entry.capability !== undefined && entry.capability.status === "enabled"
  );
  if (entries.length === 0) {
    return null;
  }
  return (
    <Panel
      title="Available experiment entries"
      aside={<DataModeBadge mode={dataMode} stale={stale} />}
    >
      <p className="muted small">
        These entries appear only because the experiment file exists and the
        scenario is in the orchestrator allowlist. Both remain bounded,
        project-owned simulations.
      </p>
      <ul className="run-link-list">
        {entries.map((entry) => {
          const capability = entry.capability;
          if (!capability) {
            return null;
          }
          const scenario = capability.scenario_ids?.[0];
          return (
            <li key={entry.name}>
              <strong>{entry.name}</strong>{" "}
              <Badge tone="pass" label="AVAILABLE" />{" "}
              <span className="mono small">
                {capability.scenario_ids?.join(", ")}
              </span>{" "}
              {scenario ? (
                <a className="row-link" href="#/scenarios">
                  Open scenario
                </a>
              ) : null}
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

export function CapabilitiesView({ apiOnline }: { apiOnline: boolean }) {
  const [payload, setPayload] = useState<CapabilitiesResponse | null>(null);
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
      .capabilities()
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

  const stale = !apiOnline;
  const kernelTrace = featureById(payload, "kernel_trace");
  const recovery = payload?.recovery;
  const optionalEntries = ["cpu_load", "sensor_fault"].filter(
    (id) => featureById(payload, id)?.status === "enabled"
  );

  return (
    <>
      <PageHeader
        title="Capabilities"
        sub="Optional features and their real status. Disabled and Unsupported are shown explicitly; no sample timeline or synthetic capability is offered."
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
          Capability status cannot be refreshed. No capability is assumed
          available while the host is unreachable.
        </Banner>
      ) : null}
      {error ? (
        <ApiErrorNotice error={error} onRetry={() => setReload((value) => value + 1)} />
      ) : null}
      {loading && payload === null ? (
        <LoadingState label="Reading host capability status…" />
      ) : null}
      {!loading && payload === null && !error ? (
        <EmptyState title="No capability document">
          The host did not return capability status. Nothing is enabled by
          default in the dashboard.
        </EmptyState>
      ) : null}

      {payload ? (
        <>
          <Panel
            title="Feature status"
            aside={<DataModeBadge mode={payload.data_mode} stale={stale} />}
          >
            <TableScroll label="Optional feature status">
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col">feature</th>
                    <th scope="col">status</th>
                    <th scope="col">reason</th>
                  </tr>
                </thead>
                <tbody>
                  {payload.capabilities.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <strong>{item.label}</strong>
                        <div className="mono small muted">{item.id}</div>
                      </td>
                      <td>
                        <CapabilityStatusBadge status={item.status} />
                      </td>
                      <td>
                        <span>{item.reason}</span>
                        {item.detail ? (
                          <div className="muted small">{item.detail}</div>
                        ) : null}
                        {item.scenario_ids && item.scenario_ids.length > 0 ? (
                          <div className="mono small">
                            scenario: {item.scenario_ids.join(", ")}
                          </div>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableScroll>
          </Panel>

          <Panel
            title="Kernel Trace Viewer"
            aside={
              <span className="indicator-row">
                <DataModeBadge mode={payload.data_mode} stale={stale} />
                <CapabilityStatusBadge
                  status={kernelTrace?.status ?? "disabled"}
                />
              </span>
            }
          >
            <EmptyState title="Kernel trace is not available">
              {kernelTrace?.reason ??
                "The host did not report a kernel-trace capability."}{" "}
              No kernel timeline is drawn: application event logs are not kernel
              traces, and a privileged trace session could not be started by the
              runner account.
            </EmptyState>
            {kernelTrace?.detail ? (
              <p className="muted small">{kernelTrace.detail}</p>
            ) : null}
          </Panel>

          <Panel
            title="Recovery backend selection"
            aside={
              <span className="indicator-row">
                <DataModeBadge mode={payload.data_mode} stale={stale} />
                <Badge tone="neutral" label="NON-INTERACTIVE" />
              </span>
            }
          >
            <fieldset className="choice-list backend-choice" disabled>
              <legend className="sr-only">Recovery backend</legend>
              {(recovery?.backends ?? []).map((backend) => (
                <label
                  key={backend.id}
                  className={`choice-row ${
                    backend.active ? "is-selected" : ""
                  }`}
                >
                  <input
                    type="radio"
                    name="recovery-backend"
                    checked={backend.active}
                    readOnly
                  />
                  <span className="choice-row__main">
                    <span className="choice-row__name">
                      {backend.label}
                      <CapabilityStatusBadge status={backend.status} />
                      {backend.active ? (
                        <Badge tone="pass" label="ACTIVE" />
                      ) : null}
                    </span>
                    <span className="choice-row__meta">{backend.reason}</span>
                  </span>
                </label>
              ))}
            </fieldset>
            <p className="muted small">
              Recovery remains local to the supervisor. The dashboard cannot
              switch backends, and HAM stays unavailable when it is not present
              on the target.
            </p>
          </Panel>

          {optionalEntries.length > 0 ? (
            <OptionalExperimentEntries
              payload={payload}
              dataMode={payload.data_mode}
              stale={stale}
            />
          ) : null}
        </>
      ) : null}
    </>
  );
}
