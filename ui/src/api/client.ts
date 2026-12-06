import type {
  BatchDetail,
  BatchesResponse,
  CapabilitiesResponse,
  CausalityResponse,
  Comparison,
  OverheadBenchmark,
  DiagnosisResponse,
  EventsPage,
  Health,
  Report,
  RunIntegrity,
  RunRecord,
  RunsResponse,
  ScenariosResponse,
  StartComparisonResponse,
  StartRunResponse
} from "./types";

export const API_BASE = (
  import.meta.env.VITE_API_BASE || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly retryable: boolean;

  constructor(
    status: number,
    code: string,
    message: string,
    retryable: boolean
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.retryable = retryable;
  }
}

export class ApiNetworkError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ApiNetworkError";
  }
}

type ErrorBody = {
  error?: { code?: unknown; message?: unknown; retryable?: unknown };
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: {
        Accept: "application/json",
        ...(init?.body ? { "Content-Type": "application/json" } : {}),
        ...init?.headers
      }
    });
  } catch (cause) {
    const detail = cause instanceof Error ? cause.message : String(cause);
    throw new ApiNetworkError(`Cannot reach the host API at ${API_BASE}: ${detail}`);
  }

  const text = await response.text();
  if (!response.ok) {
    let body: ErrorBody = {};
    try {
      body = text ? (JSON.parse(text) as ErrorBody) : {};
    } catch {
      /* A non-JSON error still maps to a clear status message. */
    }
    const code =
      typeof body.error?.code === "string"
        ? body.error.code
        : `HTTP_${response.status}`;
    const message =
      typeof body.error?.message === "string"
        ? body.error.message
        : response.statusText || "The host rejected the request.";
    const retryable =
      typeof body.error?.retryable === "boolean"
        ? body.error.retryable
        : response.status === 409 || response.status === 503;
    throw new ApiError(response.status, code, message, retryable);
  }

  if (!text) {
    return undefined as T;
  }
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new ApiError(
      response.status,
      "INVALID_RESPONSE",
      "The host returned a non-JSON response.",
      false
    );
  }
}

export const api = {
  base: API_BASE,

  health(): Promise<Health> {
    return request("/api/v1/health");
  },

  scenarios(): Promise<ScenariosResponse> {
    return request("/api/v1/scenarios");
  },

  runs(limit = 100, offset = 0): Promise<RunsResponse> {
    return request(`/api/v1/runs?limit=${limit}&offset=${offset}`);
  },

  run(runId: string): Promise<RunRecord> {
    return request(`/api/v1/runs/${encodeURIComponent(runId)}`);
  },

  events(
    runId: string,
    cursor = 0,
    limit = 500
  ): Promise<EventsPage> {
    return request(
      `/api/v1/runs/${encodeURIComponent(runId)}/events?cursor=${cursor}&limit=${limit}`
    );
  },

  startRun(input: {
    scenario_id: string;
    mode: "protected" | "unprotected";
  }): Promise<StartRunResponse> {
    return request("/api/v1/runs", {
      method: "POST",
      body: JSON.stringify(input)
    });
  },

  stopRun(runId: string): Promise<unknown> {
    return request(`/api/v1/runs/${encodeURIComponent(runId)}/stop`, {
      method: "POST"
    });
  },

  report(runId: string): Promise<Report> {
    return request(
      `/api/v1/runs/${encodeURIComponent(runId)}/report?format=json`
    );
  },

  comparison(id: string): Promise<Comparison> {
    return request(`/api/v1/comparisons/${encodeURIComponent(id)}`);
  },

  startComparison(input: {
    scenario_id: string;
    rounds: number;
  }): Promise<StartComparisonResponse> {
    return request("/api/v1/comparisons", {
      method: "POST",
      body: JSON.stringify(input)
    });
  },

  streamUrl(runId: string, cursor: number): string {
    return `${API_BASE}/api/v1/runs/${encodeURIComponent(runId)}/stream?last_event_id=${cursor}`;
  },

  reportUrl(runId: string, format: "json" | "html"): string {
    return `${API_BASE}/api/v1/runs/${encodeURIComponent(runId)}/report?format=${format}`;
  },

  capabilities(): Promise<CapabilitiesResponse> {
    return request("/api/v1/capabilities");
  },

  integrity(runId: string): Promise<RunIntegrity> {
    return request(`/api/v1/runs/${encodeURIComponent(runId)}/integrity`);
  },

  causality(runId: string): Promise<CausalityResponse> {
    return request(`/api/v1/runs/${encodeURIComponent(runId)}/causality`);
  },

  diagnosis(runId: string): Promise<DiagnosisResponse> {
    return request(`/api/v1/runs/${encodeURIComponent(runId)}/diagnosis`);
  },

  exportReportUrl(runId: string, format: "json" | "markdown"): string {
    return `${API_BASE}/api/v1/runs/${encodeURIComponent(runId)}/report/export?format=${format}`;
  },

  batches(): Promise<BatchesResponse> {
    return request("/api/v1/batches");
  },

  batch(batchId: string): Promise<BatchDetail> {
    return request(`/api/v1/batches/${encodeURIComponent(batchId)}`);
  },

  overheadBenchmark(): Promise<OverheadBenchmark> {
    return request("/api/v1/benchmarks/p1-07-overhead");
  }
};
