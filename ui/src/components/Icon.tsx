import type { ReactNode } from "react";

export type IconName =
  | "check"
  | "cross"
  | "alert"
  | "dash"
  | "dot"
  | "offline"
  | "replay"
  | "warning"
  | "clock"
  | "refresh"
  | "stop"
  | "arrow";

const PATHS: Record<IconName, ReactNode> = {
  check: <path d="M3.5 8.5 6.5 11.5 12.5 4.5" />,
  cross: <path d="M4 4l8 8M12 4l-8 8" />,
  alert: (
    <>
      <path d="M8 2.5v7" />
      <path d="M8 12.5v.5" />
    </>
  ),
  dash: <path d="M3 8h10" />,
  dot: <circle cx="8" cy="8" r="3.2" fill="currentColor" stroke="none" />,
  offline: (
    <>
      <circle cx="8" cy="8" r="5" />
      <path d="M4.5 11.5l7-7" />
    </>
  ),
  replay: (
    <>
      <path d="M3 8a5 5 0 1 0 1.7-3.7" />
      <path d="M3 2.5v3h3" />
    </>
  ),
  warning: (
    <>
      <path d="M8 2.5 14 13H2z" />
      <path d="M8 6.5v3" />
      <path d="M8 11.6v.4" />
    </>
  ),
  clock: (
    <>
      <circle cx="8" cy="8" r="5.5" />
      <path d="M8 4.5V8l2.5 1.5" />
    </>
  ),
  refresh: (
    <>
      <path d="M13 8a5 5 0 1 1-1.5-3.6" />
      <path d="M13 2.5v3H10" />
    </>
  ),
  stop: <rect x="4" y="4" width="8" height="8" />,
  arrow: <path d="M2.5 8h10M9 4.5 12.5 8 9 11.5" />
};

export function Icon({
  name,
  size = 14
}: {
  name: IconName;
  size?: number;
}) {
  return (
    <svg
      className="icon"
      width={size}
      height={size}
      viewBox="0 0 16 16"
      aria-hidden="true"
      focusable="false"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="square"
      strokeLinejoin="miter"
    >
      {PATHS[name]}
    </svg>
  );
}
