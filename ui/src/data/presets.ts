import { parse } from "yaml";

import type { ExperimentConfig } from "../api/types";

import baselineYaml from "../../../experiments/baseline.yaml?raw";
import crashYaml from "../../../experiments/fusion-crash.yaml?raw";
import delayYaml from "../../../experiments/fusion-delay.yaml?raw";

export interface Preset {
  yaml: string;
  config: ExperimentConfig | null;
}

function readPreset(yamlText: string): Preset {
  try {
    const parsed: unknown = parse(yamlText);
    if (
      parsed !== null &&
      typeof parsed === "object" &&
      "run" in parsed &&
      "assertions" in parsed
    ) {
      return { yaml: yamlText, config: parsed as ExperimentConfig };
    }
  } catch {
    /* The browser shows "config unavailable"; it never invents one. */
  }
  return { yaml: yamlText, config: null };
}

/**
 * Read-only copies bundled from the repository's frozen experiment files.
 * The host remains the authority: it validates the selected scenario and
 * returns the canonical config hash. These copies only populate the preview.
 */
export const PRESETS: Record<string, Preset> = {
  baseline: readPreset(baselineYaml),
  "fusion-crash": readPreset(crashYaml),
  "fusion-delay": readPreset(delayYaml)
};
