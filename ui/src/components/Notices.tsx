import type { ReactNode } from "react";

import { describeApiError, retryHint } from "../api/errors";
import { Icon } from "./Icon";

export function Banner({
  tone,
  title,
  children,
  live = false
}: {
  tone: "offline" | "warn" | "info" | "error" | "mock";
  title: string;
  children?: ReactNode;
  live?: boolean;
}) {
  return (
    <div
      className={`banner banner--${tone}`}
      role={tone === "error" || tone === "offline" ? "alert" : "status"}
      aria-live={live ? "polite" : undefined}
    >
      <span className="banner__icon">
        <Icon
          name={
            tone === "offline"
              ? "offline"
              : tone === "error"
                ? "cross"
                : "warning"
          }
          size={16}
        />
      </span>
      <div className="banner__body">
        <strong>{title}</strong>
        {children ? <div className="banner__text">{children}</div> : null}
      </div>
    </div>
  );
}

export function ApiErrorNotice({
  error,
  onRetry,
  retryLabel = "Retry"
}: {
  error: unknown;
  onRetry?: () => void;
  retryLabel?: string;
}) {
  const helpful = describeApiError(error);
  return (
    <div className="error-notice" role="alert">
      <div className="error-notice__head">
        <Icon name="cross" size={16} />
        <strong>{helpful.title}</strong>
        <span className="mono muted">{helpful.code}</span>
      </div>
      <p className="error-notice__detail">{helpful.detail}</p>
      <p className="error-notice__hint">{retryHint(helpful)}</p>
      <div className="error-notice__meta">
        <span>{helpful.retryable ? "Host marked retryable" : "Not retryable as-is"}</span>
        {onRetry ? (
          <button type="button" className="button button--small" onClick={onRetry}>
            <Icon name="refresh" size={12} /> {retryLabel}
          </button>
        ) : null}
      </div>
    </div>
  );
}
