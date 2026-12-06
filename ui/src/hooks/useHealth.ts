import { useEffect, useState } from "react";

import { api } from "../api/client";
import type { Health } from "../api/types";

export interface HealthState {
  status: "loading" | "online" | "offline";
  health: Health | null;
  checkedAt: string | null;
  error: string | null;
}

const HEALTH_POLL_MS = 5000;

function looksLikeMock(health: Health): boolean {
  return (
    health.mock === true ||
    health.host.toLowerCase().includes("host_only") ||
    health.host.toLowerCase().includes("host-only")
  );
}

export function isMockHealth(health: Health | null): boolean {
  return health !== null && looksLikeMock(health);
}

export function useHealth(): HealthState & { refresh: () => void } {
  const [state, setState] = useState<HealthState>({
    status: "loading",
    health: null,
    checkedAt: null,
    error: null
  });
  const [generation, setGeneration] = useState(0);

  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;

    const poll = async () => {
      try {
        const health = await api.health();
        if (cancelled) {
          return;
        }
        setState({
          status: "online",
          health,
          checkedAt: new Date().toISOString(),
          error: null
        });
      } catch (error) {
        if (cancelled) {
          return;
        }
        setState((previous) => ({
          status: "offline",
          health: previous.health,
          checkedAt: previous.checkedAt,
          error: error instanceof Error ? error.message : String(error)
        }));
      } finally {
        if (!cancelled) {
          timer = window.setTimeout(poll, HEALTH_POLL_MS);
        }
      }
    };

    void poll();

    return () => {
      cancelled = true;
      if (timer !== undefined) {
        window.clearTimeout(timer);
      }
    };
  }, [generation]);

  return {
    ...state,
    refresh: () => setGeneration((value) => value + 1)
  };
}
