import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { RunView } from "../views/RunView";
import {
  causalityFixture,
  cycleEvent,
  diagnosisFixture,
  integrityFixture,
  jsonResponse,
  RUN_ID,
  runRecord,
  runStartEvent
} from "../test/fixtures";
import { stubFetch } from "../test/support";

describe("run analysis panels", () => {
  it("surfaces incomplete integrity, evidence-graded edges, diagnosis and exports", async () => {
    const user = userEvent.setup();
    stubFetch((url) => {
      if (url.includes(`/runs/${RUN_ID}/integrity`)) {
        return jsonResponse(integrityFixture());
      }
      if (url.includes(`/runs/${RUN_ID}/causality`)) {
        return jsonResponse(causalityFixture());
      }
      if (url.includes(`/runs/${RUN_ID}/diagnosis`)) {
        return jsonResponse(diagnosisFixture());
      }
      if (url.includes("/events?")) {
        return jsonResponse({
          run_id: RUN_ID,
          events: [
            { cursor: 0, event: runStartEvent() },
            { cursor: 1, event: cycleEvent(0) }
          ],
          next_cursor: 2,
          has_more: false
        });
      }
      if (url.includes(`/api/v1/runs/${RUN_ID}`)) {
        return jsonResponse(
          runRecord({
            state: "COMPLETED",
            verdict: "PASS",
            data_mode: "replay",
            finished_at: "2026-12-05T12:00:14Z",
            report: {
              available: true,
              verdict: "PASS",
              json: "report.json",
              html: "report.html",
              sha256: "c".repeat(64)
            }
          })
        );
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    render(<RunView runId={RUN_ID} apiOnline />);

    expect((await screen.findAllByText("Data integrity")).length).toBeGreaterThan(0);
    expect(await screen.findByText("INCOMPLETE EVIDENCE")).toBeInTheDocument();
    expect(screen.getByText(/154 telemetry record/)).toBeInTheDocument();
    expect(screen.getAllByText("REPLAY").length).toBeGreaterThan(0);

    expect(await screen.findByText("Fault dependency graph")).toBeInTheDocument();
    expect(screen.getAllByText("CONFIRMED").length).toBeGreaterThan(0);
    expect(screen.getAllByText("RULE INFERRED").length).toBeGreaterThan(0);
    expect(screen.getAllByText("TEMPORAL ONLY").length).toBeGreaterThan(0);

    await user.click(screen.getByText("mitigation"));
    expect(await screen.findByText("edge-rule")).toBeInTheDocument();
    expect(
      screen.getAllByText(`${RUN_ID}/control/1/21`).length
    ).toBeGreaterThan(0);

    expect(await screen.findByText("Diagnosis")).toBeInTheDocument();
    expect(
      screen.getByText(/The injected process crash terminated fusion/)
    ).toBeInTheDocument();
    expect(screen.getAllByText("RULE BASED").length).toBeGreaterThan(0);

    expect(
      screen.getByRole("link", { name: /Export experiment report \(JSON\)/i })
    ).toHaveAttribute(
      "href",
      expect.stringContaining(`/api/v1/runs/${RUN_ID}/report/export?format=json`)
    );
    expect(
      screen.getByRole("link", { name: /Export Markdown/i })
    ).toHaveAttribute("href", expect.stringContaining("format=markdown"));
  });
});
