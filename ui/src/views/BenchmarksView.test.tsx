import { render, screen } from "@testing-library/react";

import { BenchmarksView } from "../views/BenchmarksView";
import { jsonResponse, overheadBenchmarkFixture } from "../test/fixtures";
import { stubFetch } from "../test/support";

describe("benchmark comparison view", () => {
  it("shows the recorded medians, bootstrap intervals and verbatim conclusions", async () => {
    stubFetch((url) => {
      if (url.includes("/api/v1/benchmarks/p1-07-overhead")) {
        return jsonResponse(overheadBenchmarkFixture());
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    render(<BenchmarksView apiOnline />);

    expect(await screen.findByText("Receipt identity")).toBeInTheDocument();
    expect(screen.getByText("LIVE_QNX")).toBeInTheDocument();
    expect(screen.getByText("RECORDED RECEIPT")).toBeInTheDocument();
    expect(screen.getAllByText("local-telemetry-off").length).toBeGreaterThan(0);
    expect(screen.getAllByText("dashboard-3sse").length).toBeGreaterThan(0);

    // Sample counts and both configuration medians are displayed.
    expect(screen.getAllByText("8").length).toBeGreaterThan(0);
    expect(screen.getAllByText("960").length).toBeGreaterThan(0);
    expect(screen.getAllByText("1205").length).toBeGreaterThan(0);
    expect(screen.getAllByText("245").length).toBeGreaterThan(0);

    // The interval is rendered next to its point estimate, not only a median.
    expect(screen.getByText(/\[-116, 676\.5\]/)).toBeInTheDocument();
    expect(screen.getAllByText("95% BOOTSTRAP CI").length).toBeGreaterThan(0);
    expect(document.querySelectorAll(".ci-interval").length).toBeGreaterThan(0);

    expect(
      screen.getAllByText(
        "not distinguishable inside run-to-run noise (95% bootstrap CI includes 0)"
      ).length
    ).toBe(7);
    expect(
      screen.getAllByText("NOT DISTINGUISHABLE").length
    ).toBeGreaterThan(0);

    expect(
      screen.getByText(
        /VM wall-clock and scheduler timing is not a hard real-time guarantee/
      )
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Kernel tracing was not available for this case/)
    ).toBeInTheDocument();
    expect(screen.getByText("Limits")).toBeInTheDocument();

    // This view must never draw a run timeline.
    expect(document.querySelector(".timeline")).toBeNull();
    expect(screen.queryByText("Target timeline")).not.toBeInTheDocument();
  });

  it("shows no benchmark when the host has no receipt", async () => {
    stubFetch(() =>
      jsonResponse(
        {
          error: {
            code: "BENCHMARK_UNAVAILABLE",
            message: "the P1-07 benchmark receipt is not stored on this host",
            retryable: false
          }
        },
        404
      )
    );

    render(<BenchmarksView apiOnline />);

    expect(await screen.findByText("BENCHMARK_UNAVAILABLE")).toBeInTheDocument();
    expect(
      screen.getByText("the P1-07 benchmark receipt is not stored on this host")
    ).toBeInTheDocument();
    expect(screen.queryByText("Receipt identity")).not.toBeInTheDocument();
  });
});
