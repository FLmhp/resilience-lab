import { render, screen } from "@testing-library/react";

import { CapabilitiesView } from "../views/CapabilitiesView";
import { capabilitiesFixture, jsonResponse } from "../test/fixtures";
import { stubFetch } from "../test/support";

describe("capabilities view", () => {
  it("labels unsupported features with real reasons and hides unavailable entries", async () => {
    stubFetch((url) => {
      if (url.includes("/api/v1/capabilities")) {
        return jsonResponse(capabilitiesFixture());
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    render(<CapabilitiesView apiOnline />);

    expect(await screen.findByText("Feature status")).toBeInTheDocument();
    expect(screen.getByText("Kernel Trace Viewer")).toBeInTheDocument();
    expect(
      screen.getAllByText(
        "tracelogger requires privilege not available to the runner account"
      ).length
    ).toBeGreaterThan(0);
    expect(
      screen.getAllByText("HAM is not present in the target SDK or guest image")
        .length
    ).toBeGreaterThan(0);
    expect(screen.getAllByText("UNSUPPORTED").length).toBeGreaterThanOrEqual(3);
    expect(
      screen.getAllByText(/tracelog_start: Operation not permitted/).length
    ).toBeGreaterThan(0);

    expect(screen.getByText("Recovery backend selection")).toBeInTheDocument();
    expect(screen.getByText("Supervisor")).toBeInTheDocument();
    expect(screen.getByText("HAM")).toBeInTheDocument();
    expect(screen.getByText("ACTIVE")).toBeInTheDocument();

    expect(
      await screen.findByText("Available experiment entries")
    ).toBeInTheDocument();
    expect(screen.getByText("CPU Load")).toBeInTheDocument();
    expect(screen.queryByText("Sensor Fault")).not.toBeInTheDocument();
    expect(screen.getAllByText("REPLAY").length).toBeGreaterThan(0);
  });
});
