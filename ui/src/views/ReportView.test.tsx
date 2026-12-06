import { render, screen } from "@testing-library/react";

import type { Report } from "../api/types";
import { ReportView } from "../views/ReportView";
import {
  jsonResponse,
  reportFixture,
  RUN_ID,
  runRecord
} from "../test/fixtures";
import { stubFetch as installFetch } from "../test/support";

function installReport(report: Report) {
  installFetch((url) => {
    if (url.includes("/report?format=json")) {
      return jsonResponse(report);
    }
    if (url.includes(`/api/v1/runs/${RUN_ID}`)) {
      return jsonResponse(
        runRecord({
          state: "COMPLETED",
          verdict: report.verdict,
          finished_at: "2026-12-05T12:00:14Z",
          report: {
            available: true,
            verdict: report.verdict,
            json: "report.json",
            html: "report.html",
            sha256: "a".repeat(64)
          }
        })
      );
    }
    throw new Error(`unexpected fetch ${url}`);
  });
}

describe("host report view", () => {
  it("renders a failed report as FAIL, not green", async () => {
    installReport(reportFixture("FAIL"));
    render(<ReportView runId={RUN_ID} apiOnline />);

    const badge = await screen.findByTestId("report-verdict");
    expect(badge).toHaveTextContent("FAIL");
    expect(badge).toHaveAttribute("data-tone", "fail");
    expect(
      screen.getByText("deadline miss rate 0.08 exceeds 0.01")
    ).toBeInTheDocument();
    expect(screen.getByText(/deadline miss rate/)).toBeInTheDocument();
  });

  it("renders an invalid report with null values, never zero", async () => {
    installReport(reportFixture("INVALID"));
    render(<ReportView runId={RUN_ID} apiOnline />);

    const badge = await screen.findByTestId("report-verdict");
    expect(badge).toHaveTextContent("INVALID");
    expect(badge).toHaveAttribute("data-tone", "invalid");
    expect(screen.getAllByText("null (no sample)").length).toBeGreaterThan(0);
    expect(
      screen.getByText("REQUIRED_SOURCE_MISSING: control telemetry incomplete")
    ).toBeInTheDocument();
  });

  it("marks unprotected assertion failures as advisory with the host verdict", async () => {
    const base = reportFixture("PASS");
    const unprotected = reportFixture("PASS", {
      mode: "unprotected",
      config: {
        ...base.config,
        run: { ...base.config.run, mode: "unprotected" }
      },
      assertions: base.assertions.map((assertion, index) =>
        index === 1
          ? { ...assertion, actual: 0.96, status: "FAIL" as const }
          : assertion
      )
    });
    installReport(unprotected);
    render(<ReportView runId={RUN_ID} apiOnline />);

    expect(await screen.findByTestId("report-verdict")).toHaveTextContent("PASS");
    expect(screen.getByText("ADVISORY")).toBeInTheDocument();
    expect(
      screen.getByText(/expected in unprotected mode; host verdict remains PASS/i)
    ).toBeInTheDocument();
  });
});
