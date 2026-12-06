import { useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type {
  CapabilitiesResponse,
  Mode,
  ScenarioSummary,
  TargetHealth
} from "../api/types";
import { PRESETS } from "../data/presets";
import { shortHash } from "../format";
import { navigate } from "../router";
import { Badge, TargetBadge } from "../components/Badges";
import { ApiErrorNotice, Banner } from "../components/Notices";
import {
  EmptyState,
  LoadingState,
  PageHeader,
  Panel
} from "../components/Layout";
import { ConfigView } from "../components/ConfigView";
import { Icon } from "../components/Icon";
import { useScenarios } from "../hooks/useScenarios";

function modeCopy(mode: Mode): string {
  if (mode === "unprotected") {
    return "Comparison policy: no automatic restart and no business fallback. Failures remain bounded and honestly UNAVAILABLE.";
  }
  return "Restart and local fallback enabled within the frozen recovery budget.";
}

function optionalCapabilityFor(
  scenario: ScenarioSummary
): "cpu_load" | "sensor_fault" | null {
  const key = `${scenario.scenario_id} ${scenario.name} ${scenario.source}`.toLowerCase();
  if (key.includes("cpu-load") || key.includes("cpu_load")) {
    return "cpu_load";
  }
  if (key.includes("sensor-fault") || key.includes("sensor_fault")) {
    return "sensor_fault";
  }
  return null;
}

export function BuilderView({
  apiOnline,
  target
}: {
  apiOnline: boolean;
  target: TargetHealth | null;
}) {
  const targetOnline = apiOnline && target?.state === "CONNECTED";
  const { scenarios, loading, error, reload } = useScenarios(apiOnline);
  const [capabilities, setCapabilities] = useState<CapabilitiesResponse | null>(
    null
  );
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [mode, setMode] = useState<Mode>("protected");
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<unknown>(null);

  const hasOptionalScenarios = useMemo(
    () => scenarios.some((item) => optionalCapabilityFor(item) !== null),
    [scenarios]
  );

  useEffect(() => {
    if (!apiOnline || !hasOptionalScenarios || capabilities !== null) {
      return;
    }
    let cancelled = false;
    api
      .capabilities()
      .then((response) => {
        if (!cancelled) {
          setCapabilities(response);
        }
      })
      .catch(() => {
        /* Optional entries stay hidden until the host confirms availability. */
      });
    return () => {
      cancelled = true;
    };
  }, [apiOnline, hasOptionalScenarios, capabilities]);

  const visibleScenarios = useMemo(
    () =>
      scenarios.filter((item) => {
        const capabilityId = optionalCapabilityFor(item);
        if (capabilityId === null) {
          return true;
        }
        return (
          capabilities?.capabilities.find(
            (candidate) => candidate.id === capabilityId
          )?.status === "enabled"
        );
      }),
    [scenarios, capabilities]
  );

  useEffect(() => {
    if (visibleScenarios.length === 0) {
      return;
    }
    const current = visibleScenarios.find(
      (item) => item.scenario_id === selectedId
    );
    if (!current) {
      const first = visibleScenarios[0];
      if (first) {
        setSelectedId(first.scenario_id);
        setMode(first.mode);
      }
    }
  }, [visibleScenarios, selectedId]);

  const selected: ScenarioSummary | null = useMemo(
    () => visibleScenarios.find((item) => item.scenario_id === selectedId) ?? null,
    [visibleScenarios, selectedId]
  );

  const preset = selected ? PRESETS[selected.scenario_id] : undefined;
  const config = selected?.config ?? preset?.config ?? null;
  const yaml = preset?.yaml ?? null;

  async function start() {
    if (!selected) {
      return;
    }
    setStarting(true);
    setStartError(null);
    try {
      const response = await api.startRun({
        scenario_id: selected.scenario_id,
        mode
      });
      navigate({ name: "run", runId: response.run_id });
    } catch (cause) {
      setStartError(cause);
    } finally {
      setStarting(false);
    }
  }

  const startDisabled = !apiOnline || !targetOnline || !selected || starting;

  return (
    <>
      <PageHeader
        title="Scenarios"
        sub="Choose a frozen experiment and policy. The host validates the scenario, starts the one real run, and owns the verdict."
      />

      {!apiOnline ? (
        <Banner tone="offline" title="Host API OFFLINE">
          Scenario data cannot be refreshed and no run can start. Nothing is
          cached as if it were live.
        </Banner>
      ) : !targetOnline ? (
        <Banner tone="offline" title="Target OFFLINE">
          The host cannot reach the QNX target
          {target?.last_error ? `: ${target.last_error}.` : "."} Scenario
          configuration is still readable, but Start is disabled until a fresh
          health check reports the target ONLINE.
        </Banner>
      ) : null}

      {error ? <ApiErrorNotice error={error} onRetry={reload} /> : null}
      {loading && scenarios.length === 0 ? (
        <LoadingState label="Loading scenarios from the host…" />
      ) : null}

      {scenarios.length === 0 && !loading && !error ? (
        <EmptyState title="The host returned no scenarios">
          The allowlist under <code>experiments/</code> is empty or unavailable.
          Nothing is invented in the browser.
        </EmptyState>
      ) : null}

      {scenarios.length > 0 && visibleScenarios.length === 0 ? (
        <EmptyState title="No enabled scenarios">
          The host listed only optional experiments whose capabilities are not
          confirmed enabled. They stay hidden until <code>/capabilities</code>{" "}
          reports them available.
        </EmptyState>
      ) : null}

      {visibleScenarios.length > 0 ? (
        <div className="builder-grid">
          <Panel title="Available scenarios" className="builder-list">
            <fieldset className="choice-list">
              <legend className="sr-only">Scenario</legend>
              {visibleScenarios.map((scenario) => {
                const checked = scenario.scenario_id === selectedId;
                return (
                  <label
                    key={scenario.scenario_id}
                    className={`choice-row ${checked ? "is-selected" : ""}`}
                  >
                    <input
                      type="radio"
                      name="scenario"
                      value={scenario.scenario_id}
                      checked={checked}
                      onChange={() => {
                        setSelectedId(scenario.scenario_id);
                        setMode(scenario.mode);
                        setStartError(null);
                      }}
                    />
                    <span className="choice-row__main">
                      <span className="choice-row__name">
                        {scenario.name}
                        {scenario.config_hash ? (
                          <Badge
                            tone="neutral"
                            label={shortHash(scenario.config_hash, 10)}
                            title={`config hash ${scenario.config_hash}`}
                          />
                        ) : null}
                      </span>
                      <span className="choice-row__meta mono">
                        {scenario.source} · schema {scenario.schema_version}
                      </span>
                    </span>
                  </label>
                );
              })}
            </fieldset>
          </Panel>

          <div className="builder-detail">
            <Panel title="Run policy">
              <fieldset className="mode-choice">
                <legend className="sr-only">Run mode</legend>
                {(["protected", "unprotected"] as const).map((value) => (
                  <label
                    key={value}
                    className={`mode-card ${mode === value ? "is-selected" : ""}`}
                  >
                    <input
                      type="radio"
                      name="mode"
                      value={value}
                      checked={mode === value}
                      onChange={() => {
                        setMode(value);
                        setStartError(null);
                      }}
                    />
                    <span>
                      <strong>{value}</strong>
                      <span className="mode-card__copy">{modeCopy(value)}</span>
                    </span>
                  </label>
                ))}
              </fieldset>
              <div className="start-row">
                <button
                  type="button"
                  className="button button--primary"
                  onClick={() => void start()}
                  disabled={startDisabled}
                  title={
                    !apiOnline
                      ? "Host API is offline"
                      : !targetOnline
                        ? "Target is offline"
                        : undefined
                  }
                >
                  <Icon name="arrow" size={14} />{" "}
                  {starting ? "Starting…" : "Start run"}
                </button>
                <TargetBadge
                  target={target}
                  apiOnline={apiOnline}
                  testId="builder-target"
                />
                <span className="muted small">
                  {apiOnline && targetOnline
                    ? "The host queues one run at a time."
                    : "Start is disabled until the target is ONLINE."}
                </span>
              </div>
              {startError ? (
                <ApiErrorNotice
                  error={startError}
                  onRetry={() => void start()}
                  retryLabel="Retry start"
                />
              ) : null}
            </Panel>

            <Panel
              title="Validated configuration"
              aside={
                <span className="mono small">
                  {selected?.config_hash
                    ? `sha256 ${shortHash(selected.config_hash, 16)}`
                    : "hash unavailable"}
                </span>
              }
            >
              {selected ? (
                <>
                  <div className="config-meta">
                    <span>
                      config hash{" "}
                      <code className="hash">{selected.config_hash}</code>
                    </span>
                    <span className="muted small">
                      source <code>{selected.source}</code>
                    </span>
                  </div>
                  <ConfigView
                    config={config}
                    yaml={yaml}
                    origin={selected.config ? "host" : "bundled"}
                  />
                </>
              ) : (
                <LoadingState label="Select a scenario…" />
              )}
            </Panel>
          </div>
        </div>
      ) : null}
    </>
  );
}
