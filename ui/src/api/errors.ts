import { ApiError, ApiNetworkError } from "./client";

export interface HelpfulError {
  title: string;
  detail: string;
  code: string;
  retryable: boolean;
}

/**
 * Turn the host's frozen error body into text a person can act on.
 * The host message is always preserved verbatim as the detail.
 */
export function describeApiError(error: unknown): HelpfulError {
  if (error instanceof ApiNetworkError) {
    return {
      title: "Host API OFFLINE",
      detail: error.message,
      code: "API_OFFLINE",
      retryable: true
    };
  }
  if (!(error instanceof ApiError)) {
    return {
      title: "Request failed",
      detail: error instanceof Error ? error.message : String(error),
      code: "UNKNOWN",
      retryable: false
    };
  }

  const shared = {
    detail: error.message,
    code: error.code,
    retryable: error.retryable
  };

  switch (error.code) {
    case "INVALID_REQUEST":
      return {
        title: "Host rejected the request",
        ...shared
      };
    case "RUN_ACTIVE":
      return {
        title: "Target is busy",
        ...shared
      };
    case "TARGET_UNAVAILABLE":
      return {
        title: "Target is offline",
        ...shared
      };
    case "TARGET_BLOCKED":
      return {
        title: "Target blocked the run",
        ...shared
      };
    case "NOT_FOUND":
      return {
        title: "Not found",
        ...shared
      };
    case "REPORT_NOT_READY":
      return {
        title: "Report is not ready",
        ...shared
      };
    case "INTERNAL_ERROR":
      return {
        title: "Host error",
        ...shared
      };
    default:
      if (error.status === 409) {
        return { title: "Target is busy", ...shared };
      }
      if (error.status === 503) {
        return { title: "Target is offline", ...shared };
      }
      if (error.status === 400 || error.status === 422) {
        return { title: "Host rejected the request", ...shared };
      }
      return { title: `Request failed (${error.status})`, ...shared };
  }
}

export function retryHint(error: HelpfulError): string {
  if (error.code === "API_OFFLINE") {
    return "Start the host API, then use Retry. Nothing was started in the browser.";
  }
  if (error.code === "RUN_ACTIVE") {
    return "Wait for the active run to finish, or stop it from its run page.";
  }
  if (error.code === "TARGET_UNAVAILABLE") {
    return "Check the QNX VM and the pinned target connection. Retry once the target is ONLINE.";
  }
  if (error.code === "TARGET_BLOCKED") {
    return "The target refused preflight. Follow the host message; this request is not retryable as-is.";
  }
  if (error.retryable) {
    return "The host marked this error retryable.";
  }
  return "Fix the request before trying again.";
}
