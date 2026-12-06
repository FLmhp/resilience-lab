import type { ReactNode } from "react";

import type {
  AssertionStatus,
  DataMode,
  RunState,
  TargetHealth,
  Verdict
} from "../api/types";
import { Icon } from "./Icon";
import type { IconName } from "./Icon";

export type Tone =
  | "pass"
  | "fail"
  | "invalid"
  | "warn"
  | "neutral"
  | "info"
  | "live"
  | "replay"
  | "offline";

function verdictTone(verdict: Verdict): Tone {
  switch (verdict) {
    case "PASS":
      return "pass";
    case "FAIL":
      return "fail";
    case "INVALID":
      return "invalid";
    case "NOT_EVALUATED":
      return "neutral";
  }
}

function verdictIcon(verdict: Verdict): IconName {
  switch (verdict) {
    case "PASS":
      return "check";
    case "FAIL":
      return "cross";
    case "INVALID":
      return "alert";
    case "NOT_EVALUATED":
      return "dash";
  }
}

function stateTone(state: string): Tone {
  switch (state) {
    case "RUNNING":
    case "COLLECTING":
    case "VERIFYING":
      return "info";
    case "QUEUED":
    case "CONNECTING":
      return "neutral";
    case "COMPLETED":
      return "neutral";
    case "ABORTED":
      return "invalid";
    case "ERROR":
      return "fail";
    default:
      return "neutral";
  }
}

function assertionTone(status: AssertionStatus): Tone {
  switch (status) {
    case "PASS":
      return "pass";
    case "FAIL":
      return "fail";
    case "INVALID":
      return "invalid";
  }
}

export function Badge({
  tone,
  icon,
  label,
  title,
  testId
}: {
  tone: Tone;
  icon?: IconName;
  label: ReactNode;
  title?: string;
  testId?: string;
}) {
  return (
    <span
      className={`badge badge--${tone}`}
      data-tone={tone}
      title={title}
      data-testid={testId}
    >
      {icon ? <Icon name={icon} size={12} /> : null}
      <span className="badge__text">{label}</span>
    </span>
  );
}

export function VerdictBadge({
  verdict,
  testId
}: {
  verdict: Verdict;
  testId?: string;
}) {
  return (
    <Badge
      tone={verdictTone(verdict)}
      icon={verdictIcon(verdict)}
      label={verdict}
      testId={testId}
    />
  );
}

export function StateBadge({
  state,
  testId
}: {
  state: RunState | string;
  testId?: string;
}) {
  return (
    <Badge
      tone={stateTone(state)}
      icon={state === "RUNNING" ? "dot" : undefined}
      label={state}
      testId={testId}
    />
  );
}

export function DataModeBadge({
  mode,
  stale = false,
  testId
}: {
  mode: DataMode | string | null | undefined;
  stale?: boolean;
  testId?: string;
}) {
  if (mode === "live") {
    return (
      <span className="data-mode-wrap">
        <Badge
          tone="live"
          icon="dot"
          label="LIVE"
          title="Host-labelled live target data"
          testId={testId}
        />
        {stale ? <Badge tone="warn" label="STALE" title="The host API is unreachable; this is the last snapshot" /> : null}
      </span>
    );
  }
  if (mode === "replay") {
    return (
      <Badge
        tone="replay"
        icon="replay"
        label="REPLAY"
        title="Host-labelled replay of stored events"
        testId={testId}
      />
    );
  }
  return <Badge tone="neutral" label="DATA UNKNOWN" testId={testId} />;
}

export function TargetBadge({
  target,
  apiOnline,
  testId
}: {
  target: TargetHealth | null | undefined;
  apiOnline: boolean;
  testId?: string;
}) {
  const online = apiOnline && target?.state === "CONNECTED";
  if (online) {
    return (
      <Badge
        tone="pass"
        icon="dot"
        label="ONLINE"
        title={target?.transport ? `Connected via ${target.transport}` : "Target connected"}
        testId={testId}
      />
    );
  }
  const detail = !apiOnline
    ? "Host API unreachable"
    : target?.last_error
      ? `Target: ${target.last_error}`
      : `Target state: ${target?.state ?? "UNKNOWN"}`;
  return (
    <Badge
      tone="offline"
      icon="offline"
      label="OFFLINE"
      title={detail}
      testId={testId}
    />
  );
}

export function AssertionStatusBadge({ status }: { status: AssertionStatus }) {
  return (
    <Badge
      tone={assertionTone(status)}
      icon={status === "PASS" ? "check" : status === "FAIL" ? "cross" : "alert"}
      label={status}
      testId="assertion-status"
    />
  );
}

export function Indicator({
  label,
  children
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <div className="indicator">
      <span className="indicator__label">{label}</span>
      {children}
    </div>
  );
}
