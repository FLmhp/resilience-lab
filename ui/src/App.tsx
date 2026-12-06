import { useHealth, isMockHealth } from "./hooks/useHealth";
import { useHashRoute } from "./hooks/useHashRoute";
import { api } from "./api/client";
import type { Health } from "./api/types";
import { Badge } from "./components/Badges";
import { Banner } from "./components/Notices";
import { LoadingState, PageHeader, Panel } from "./components/Layout";
import { RunsView } from "./views/RunsView";
import { BuilderView } from "./views/BuilderView";
import { RunView } from "./views/RunView";
import { ReportView } from "./views/ReportView";
import { CompareView } from "./views/CompareView";
import { CapabilitiesView } from "./views/CapabilitiesView";
import { BatchesView } from "./views/BatchesView";
import { BenchmarksView } from "./views/BenchmarksView";
import type { Route } from "./router";

function apiBadge(status: "loading" | "online" | "offline") {
  if (status === "online") {
    return <Badge tone="pass" icon="dot" label="ONLINE" />;
  }
  if (status === "loading") {
    return <Badge tone="neutral" icon="clock" label="CHECKING" />;
  }
  return <Badge tone="offline" icon="offline" label="OFFLINE" />;
}

function dataBadge(health: Health | null, apiOnline: boolean) {
  if (!apiOnline) {
    return <Badge tone="offline" label="UNAVAILABLE" />;
  }
  if (health?.data_mode === "live") {
    return <Badge tone="live" icon="dot" label="LIVE" />;
  }
  if (health?.data_mode === "replay") {
    return <Badge tone="replay" icon="replay" label="REPLAY" />;
  }
  return <Badge tone="neutral" label="UNKNOWN" />;
}

function StatusStrip({
  health,
  status
}: {
  health: Health | null;
  status: "loading" | "online" | "offline";
}) {
  const apiOnline = status === "online";
  const targetOnline = apiOnline && health?.target.state === "CONNECTED";
  return (
    <div className="status-strip" aria-label="Connection status">
      <div className="status-cell">
        <span className="status-cell__label">Host API</span>
        {apiBadge(status)}
      </div>
      <div className="status-cell">
        <span className="status-cell__label">Target</span>
        {targetOnline ? (
          <Badge
            tone="pass"
            icon="dot"
            label="ONLINE"
            title={health?.target.transport}
          />
        ) : status === "loading" ? (
          <Badge tone="neutral" icon="clock" label="CHECKING" />
        ) : status === "offline" ? (
          <Badge
            tone="neutral"
            icon="dash"
            label="UNKNOWN"
            title="Host API unreachable; the target state is unknown, not confirmed offline"
          />
        ) : (
          <Badge
            tone="offline"
            icon="offline"
            label="OFFLINE"
            title={health?.target.last_error ?? health?.target.state}
          />
        )}
      </div>
      <div className="status-cell">
        <span className="status-cell__label">API data mode</span>
        {dataBadge(health, apiOnline)}
      </div>
      <div className="status-cell status-cell--wide">
        <span className="status-cell__label">Host</span>
        <span className="mono small" title={health?.version}>
          {status === "online"
            ? `${health?.host ?? "host"} · ${health?.version ?? "?"}`
            : status === "loading"
              ? "checking…"
              : "unreachable"}
        </span>
      </div>
    </div>
  );
}

function navClass(current: string, name: string): string {
  return current === name ? "rail-link is-current" : "rail-link";
}

function routeName(route: Route): string {
  switch (route.name) {
    case "runs":
      return "runs";
    case "scenarios":
      return "scenarios";
    case "compare":
      return "compare";
    case "capabilities":
      return "capabilities";
    case "batches":
      return "batches";
    case "benchmarks":
      return "benchmarks";
    case "run":
    case "report":
      return "runs";
    default:
      return "not-found";
  }
}

function RouteView({
  route,
  apiOnline,
  health
}: {
  route: Route;
  apiOnline: boolean;
  health: Health | null;
}) {
  switch (route.name) {
    case "runs":
      return <RunsView apiOnline={apiOnline} />;
    case "scenarios":
      return <BuilderView apiOnline={apiOnline} target={health?.target ?? null} />;
    case "run":
      return <RunView runId={route.runId} apiOnline={apiOnline} />;
    case "report":
      return <ReportView runId={route.runId} apiOnline={apiOnline} />;
    case "compare":
      return (
        <CompareView comparisonId={route.comparisonId} apiOnline={apiOnline} />
      );
    case "capabilities":
      return <CapabilitiesView apiOnline={apiOnline} />;
    case "batches":
      return <BatchesView apiOnline={apiOnline} />;
    case "benchmarks":
      return <BenchmarksView apiOnline={apiOnline} />;
    case "not-found":
      return (
        <>
          <PageHeader title="Page not found" sub={route.path} />
          <Panel title="Navigation">
            <p>
              Use <a href="#/runs">Runs</a>, <a href="#/scenarios">Scenarios</a>,{" "}
              <a href="#/compare">Compare</a> or{" "}
              <a href="#/benchmarks">Benchmarks</a>.
            </p>
          </Panel>
        </>
      );
  }
}

export function App() {
  const route = useHashRoute();
  const { health, status, error, refresh } = useHealth();
  const apiOnline = status === "online";
  const mock = isMockHealth(health);
  const current = routeName(route);

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main">
        Skip to main content
      </a>
      <header className="topbar">
        <div className="brand">
          <span className="brand__mark" aria-hidden="true">
            RL
          </span>
          <span className="brand__text">
            <strong>ResilienceLab</strong>
            <span>QNX resilience console</span>
          </span>
        </div>
        <StatusStrip health={health} status={status} />
      </header>

      <aside className="rail">
        <nav className="rail__nav" aria-label="Primary">
          <a
            className={navClass(current, "runs")}
            href="#/runs"
            aria-current={current === "runs" ? "page" : undefined}
          >
            Runs
          </a>
          <a
            className={navClass(current, "scenarios")}
            href="#/scenarios"
            aria-current={current === "scenarios" ? "page" : undefined}
          >
            Scenarios
          </a>
          <a
            className={navClass(current, "compare")}
            href="#/compare"
            aria-current={current === "compare" ? "page" : undefined}
          >
            Compare
          </a>
          <a
            className={navClass(current, "capabilities")}
            href="#/capabilities"
            aria-current={current === "capabilities" ? "page" : undefined}
          >
            Capabilities
          </a>
          <a
            className={navClass(current, "batches")}
            href="#/batches"
            aria-current={current === "batches" ? "page" : undefined}
          >
            Batches
          </a>
          <a
            className={navClass(current, "benchmarks")}
            href="#/benchmarks"
            aria-current={current === "benchmarks" ? "page" : undefined}
          >
            Benchmarks
          </a>
        </nav>
        <div className="rail__meta">
          <div>
            <span className="rail__label">API</span>
            <code className="rail__code">{api.base}</code>
          </div>
          <div>
            <span className="rail__label">Data policy</span>
            <span className="rail__value">
              Host-computed verdicts only. UI never evaluates assertions.
            </span>
          </div>
          <div>
            <span className="rail__label">Time</span>
            <span className="rail__value mono">
              Target mono_us − RUN_START.start_us
            </span>
          </div>
        </div>
      </aside>

      <main id="main" className="main" tabIndex={-1}>
        {mock ? (
          <Banner tone="mock" title="HOST_ONLY mock — synthetic data, not QNX evidence">
            This dashboard is connected to the local test mock. Every run,
            verdict, event and metric on screen is synthetic. Do not cite it as
            a live result.
          </Banner>
        ) : null}

        {status === "offline" ? (
          <Banner tone="offline" title="Host API OFFLINE">
            {error ?? `Cannot reach ${api.base}.`} Retained data is labelled as a
            last snapshot; it is never presented as live.{" "}
            <button type="button" className="button button--small" onClick={refresh}>
              Retry now
            </button>
          </Banner>
        ) : null}

        {status === "loading" ? (
          <LoadingState label="Checking the host API…" />
        ) : (
          <RouteView route={route} apiOnline={apiOnline} health={health} />
        )}
      </main>
    </div>
  );
}
