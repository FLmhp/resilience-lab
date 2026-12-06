import { render, screen } from "@testing-library/react";

import { RunsView } from "../views/RunsView";
import {
  jsonResponse,
  RUN_ID,
  RUN_ID_2,
  runRecord
} from "../test/fixtures";
import { stubFetch } from "../test/support";

describe("runs list", () => {
  it("shows state, verdict and data mode for live and replay runs", async () => {
    stubFetch((url) => {
      if (url.includes("/api/v1/runs?limit=100&offset=0")) {
        return jsonResponse({
          runs: [
            runRecord({
              run_id: RUN_ID,
              state: "COMPLETED",
              verdict: "FAIL",
              data_mode: "live",
              finished_at: "2026-12-05T12:00:14Z"
            }),
            runRecord({
              run_id: RUN_ID_2,
              state: "COMPLETED",
              verdict: "PASS",
              data_mode: "replay",
              scenario_id: "baseline",
              finished_at: "2026-12-05T11:00:14Z"
            })
          ],
          limit: 100,
          offset: 0
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    render(<RunsView apiOnline />);

    expect(await screen.findByText("Run history")).toBeInTheDocument();
    expect(screen.getByText("LIVE")).toBeInTheDocument();
    expect(screen.getByText("REPLAY")).toBeInTheDocument();
    expect(screen.getAllByText("FAIL")).toHaveLength(1);
    expect(screen.getAllByText("PASS")).toHaveLength(1);
    expect(screen.getAllByText("COMPLETED")).toHaveLength(2);
  });
});
