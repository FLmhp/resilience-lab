import { render, screen } from "@testing-library/react";

import { DiagnosisPanels } from "./AnalysisPanels";
import {
  diagnosisFixture,
  llmDiagnosisFixture
} from "../test/fixtures";
import type { LlmDiagnosisEnvelope } from "../api/types";

describe("diagnosis panels", () => {
  it("shows the rule-based and LLM diagnoses side by side with verified citations", () => {
    render(
      <DiagnosisPanels
        diagnosis={diagnosisFixture({
          llm_diagnosis: llmDiagnosisFixture()
        })}
        error={null}
        loading={false}
        dataMode="replay"
      />
    );

    expect(screen.getAllByText("RULE BASED").length).toBeGreaterThan(0);
    expect(screen.getByText("LLM diagnosis")).toBeInTheDocument();
    expect(screen.getByText("LLM")).toBeInTheDocument();
    expect(screen.getAllByText("deepseek-chat").length).toBeGreaterThan(0);
    expect(screen.getAllByText("CITATIONS VERIFIED").length).toBeGreaterThan(0);
    expect(screen.getByText("CAPPED")).toBeInTheDocument();
    expect(screen.getByText(/1410/)).toBeInTheDocument();
    expect(
      screen.getByText(/runs outside the control path/)
    ).toBeInTheDocument();
  });

  it("hides the LLM panel when the opt-in flag is off", () => {
    const disabled: LlmDiagnosisEnvelope = llmDiagnosisFixture({
      enabled: false,
      available: false,
      status: "disabled",
      label: null,
      diagnosis: null,
      reason: "LLM diagnostics are opt-in and off by default"
    });
    render(
      <DiagnosisPanels
        diagnosis={diagnosisFixture({ llm_diagnosis: disabled })}
        error={null}
        loading={false}
        dataMode="replay"
      />
    );
    expect(screen.queryByText("LLM diagnosis")).not.toBeInTheDocument();
    expect(screen.getAllByText("RULE BASED").length).toBeGreaterThan(0);
  });

  it("shows an unavailable LLM panel without hiding the rule-based result", () => {
    const unavailable: LlmDiagnosisEnvelope = llmDiagnosisFixture({
      available: false,
      status: "llm_unavailable",
      code: "rate_limited",
      reason: "DeepSeek rate-limited the request; no blind retry was made",
      diagnosis: null
    });
    render(
      <DiagnosisPanels
        diagnosis={diagnosisFixture({ llm_diagnosis: unavailable })}
        error={null}
        loading={false}
        dataMode="replay"
      />
    );
    expect(screen.getByText("LLM diagnosis")).toBeInTheDocument();
    expect(screen.getByText("llm_unavailable")).toBeInTheDocument();
    expect(screen.getByText("rate_limited")).toBeInTheDocument();
    expect(screen.getAllByText("RULE BASED").length).toBeGreaterThan(0);
  });
});
