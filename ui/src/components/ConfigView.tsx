import type { ExperimentConfig } from "../api/types";
import { formatScalar } from "../format";
import { EmptyState } from "./Layout";

function RunFacts({ config }: { config: ExperimentConfig }) {
  const rows: [string, string][] = [
    ["duration", `${config.run.duration_ms} ms`],
    ["warmup", `${config.run.warmup_ms} ms`],
    ["period", `${config.run.period_us} µs`],
    ["deadline", `${config.run.deadline_us} µs`],
    ["mode", config.run.mode],
    ["IPC timeout", `${config.run.ipc_timeout_us} µs`],
    ["max sample age", `${config.run.max_sample_age_us} µs`],
    ["seed", String(config.seed)],
    ["workload", config.workload]
  ];
  return (
    <table className="facts-table">
      <caption className="sr-only">Validated run configuration</caption>
      <tbody>
        {rows.map(([label, value]) => (
          <tr key={label}>
            <th scope="row">{label}</th>
            <td className="mono">{value}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function ConfigView({
  config,
  yaml,
  origin
}: {
  config: ExperimentConfig | null;
  yaml: string | null;
  origin: "host" | "bundled";
}) {
  if (config === null) {
    return (
      <EmptyState title="Config snapshot unavailable">
        The host did not include a config object and this scenario has no
        bundled preset. The host still validates the scenario on start; the UI
        does not invent parameters.
      </EmptyState>
    );
  }

  return (
    <div className="config-view">
      <p className="config-view__origin">
        {origin === "host" ? (
          <>Host-provided validated config snapshot.</>
        ) : (
          <>
            Read-only copy of the repository preset. The host revalidates and
            hashes this config on start; the hash above is authoritative.
          </>
        )}
      </p>

      <h3>Run</h3>
      <RunFacts config={config} />

      <h3>Fault</h3>
      {config.fault === null ? (
        <p className="muted">No fault in this scenario (baseline).</p>
      ) : (
        <table className="facts-table">
          <caption className="sr-only">Fault parameters</caption>
          <tbody>
            <tr>
              <th scope="row">id</th>
              <td className="mono">{config.fault.id}</td>
            </tr>
            <tr>
              <th scope="row">type</th>
              <td className="mono">{config.fault.type}</td>
            </tr>
            <tr>
              <th scope="row">target</th>
              <td className="mono">{config.fault.target}</td>
            </tr>
            <tr>
              <th scope="row">at</th>
              <td className="mono">{config.fault.at_ms} ms</td>
            </tr>
            {config.fault.delay_ms !== undefined ? (
              <tr>
                <th scope="row">delay</th>
                <td className="mono">{config.fault.delay_ms} ms</td>
              </tr>
            ) : null}
            {config.fault.hold_ms !== undefined ? (
              <tr>
                <th scope="row">hold</th>
                <td className="mono">{config.fault.hold_ms} ms</td>
              </tr>
            ) : null}
          </tbody>
        </table>
      )}

      <h3>Recovery</h3>
      <table className="facts-table">
        <caption className="sr-only">Recovery parameters</caption>
        <tbody>
          <tr>
            <th scope="row">restart</th>
            <td className="mono">{String(config.recovery.restart)}</td>
          </tr>
          <tr>
            <th scope="row">max restarts</th>
            <td className="mono">{config.recovery.max_restarts}</td>
          </tr>
          <tr>
            <th scope="row">backoff</th>
            <td className="mono">{config.recovery.backoff_ms} ms</td>
          </tr>
          <tr>
            <th scope="row">stable cycles</th>
            <td className="mono">{config.recovery.stable_cycles}</td>
          </tr>
        </tbody>
      </table>

      <h3>Assertions</h3>
      <table className="facts-table">
        <caption className="sr-only">Frozen assertions</caption>
        <thead>
          <tr>
            <th scope="col">metric</th>
            <th scope="col">op</th>
            <th scope="col">value</th>
          </tr>
        </thead>
        <tbody>
          {config.assertions.map((assertion) => (
            <tr key={assertion.metric}>
              <td className="mono">{assertion.metric}</td>
              <td className="mono">{assertion.op}</td>
              <td className="mono">{formatScalar(assertion.value)}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {yaml ? (
        <details className="raw-config">
          <summary>Raw YAML preset</summary>
          <pre>{yaml}</pre>
        </details>
      ) : null}
    </div>
  );
}
