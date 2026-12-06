import { render, screen } from "@testing-library/react";

import { BatchesView } from "../views/BatchesView";
import {
  batchResultFixture,
  jsonResponse
} from "../test/fixtures";
import { stubFetch } from "../test/support";

describe("batch results view", () => {
  it("shows host aggregates, verdicts and benchmark deltas without recomputing", async () => {
    const batch = batchResultFixture();
    stubFetch((url) => {
      if (url.includes(`/api/v1/batches/${batch.batch_id}`)) {
        return jsonResponse(batch);
      }
      if (url.includes("/api/v1/batches")) {
        return jsonResponse({
          schema_version: 1,
          directory: "artifacts/batches",
          count: 1,
          batches: [
            {
              batch_id: batch.batch_id,
              file: "batch.json",
              kind: "batch-result",
              schema_version: 1,
              suite: "p0-regression",
              started_at: batch.started_at,
              finished_at: batch.finished_at,
              data_mode: "replay",
              verification_scope: "HOST_ONLY",
              host_only: true,
              cancelled: false,
              exit_code: 2,
              summary: batch.summary,
              baseline: { comparable: true, reason: null }
            }
          ],
          invalid: []
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    render(<BatchesView apiOnline />);

    expect(await screen.findByText("Batch result")).toBeInTheDocument();
    expect(screen.getAllByText("p0-regression").length).toBeGreaterThan(0);
    expect(screen.getAllByText("HOST_ONLY").length).toBeGreaterThan(0);
    expect(screen.getAllByText("PASS").length).toBeGreaterThan(0);
    expect(screen.getAllByText("INVALID").length).toBeGreaterThan(0);

    expect(await screen.findByText("Metric aggregates")).toBeInTheDocument();
    expect(screen.getAllByText("0.101").length).toBeGreaterThan(0);
    expect(screen.getAllByText("190").length).toBeGreaterThan(0);

    expect(screen.getByText("Benchmark comparison")).toBeInTheDocument();
    expect(screen.getAllByText("-10").length).toBeGreaterThan(0);
    expect(
      screen.getByText(/Bars are proportional within each metric/i)
    ).toBeInTheDocument();
  });

  it("states clearly when no batch result exists", async () => {
    stubFetch((url) => {
      if (url.includes("/api/v1/batches")) {
        return jsonResponse({
          schema_version: 1,
          directory: "artifacts/batches",
          count: 0,
          batches: [],
          invalid: []
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    });
    render(<BatchesView apiOnline />);
    expect(await screen.findByText("No batch results found")).toBeInTheDocument();
    expect(screen.getByText("artifacts/batches")).toBeInTheDocument();
  });
});
