import { useEffect, useState } from "react";

import { api } from "../api/client";
import type { ScenarioSummary } from "../api/types";

export interface ScenariosState {
  loading: boolean;
  scenarios: ScenarioSummary[];
  error: unknown;
  reload: () => void;
}

export function useScenarios(enabled: boolean): ScenariosState {
  const [scenarios, setScenarios] = useState<ScenarioSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [generation, setGeneration] = useState(0);

  useEffect(() => {
    if (!enabled) {
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    api
      .scenarios()
      .then((response) => {
        if (!cancelled) {
          setScenarios(response.scenarios);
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
  }, [enabled, generation]);

  return {
    loading,
    scenarios,
    error,
    reload: () => setGeneration((value) => value + 1)
  };
}
