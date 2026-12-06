import { render, screen } from "@testing-library/react";

import {
  CapabilitiesView,
  CapabilityStatusBadge
} from "../views/CapabilitiesView";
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
        "tracelogger: tracelog_start: Operation not permitted (the runner account has no trace privilege)"
      ).length
    ).toBeGreaterThan(0);
    expect(
      screen.getAllByText(
        "HAM is not present in the target SDK or guest image; no lawful HAM component is available to compare"
      ).length
    ).toBeGreaterThan(0);
    expect(screen.getAllByText("UNSUPPORTED").length).toBeGreaterThanOrEqual(3);
    expect(
      screen.getAllByText(/tracelog_start: Operation not permitted/).length
    ).toBeGreaterThan(0);

    // Kernel trace stays unsupported with no timeline drawn from app events.
    expect(
      screen.getByText(/No kernel timeline is drawn/)
    ).toBeInTheDocument();
    expect(document.querySelector(".timeline")).toBeNull();
    expect(screen.queryByText("Target timeline")).not.toBeInTheDocument();

    expect(screen.getByText("Recovery backend selection")).toBeInTheDocument();
    expect(screen.getByText("Supervisor")).toBeInTheDocument();
    expect(screen.getByText("HAM")).toBeInTheDocument();
    expect(screen.getByText("ACTIVE")).toBeInTheDocument();

    const backends = Array.from(
      document.querySelectorAll<HTMLInputElement>(
        'input[name="recovery-backend"]'
      )
    );
    expect(backends).toHaveLength(2);
    expect(
      document.querySelector<HTMLFieldSetElement>("fieldset.backend-choice")
        ?.disabled
    ).toBe(true);
    expect(backends.filter((input) => input.checked)).toHaveLength(1);
    expect(backends[0]?.checked).toBe(true);
    expect(backends[1]?.checked).toBe(false);

    // P2-02 is optional and not live-validated; the view must not imply it is.
    expect(
      screen.getByText(/live QNX validation is BLOCKED/)
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/live validation passed/i)
    ).not.toBeInTheDocument();

    expect(
      await screen.findByText("Available experiment entries")
    ).toBeInTheDocument();
    expect(screen.getByText("CPU Load")).toBeInTheDocument();
    expect(screen.queryByText("Sensor Fault")).not.toBeInTheDocument();
    expect(screen.getAllByText("REPLAY").length).toBeGreaterThan(0);
  });
});

describe("capability status badge", () => {
  it("shows a live-validated optional feature as supported, not disabled", () => {
    render(<CapabilityStatusBadge status="supported" />);
    expect(screen.getByText("SUPPORTED (OPTIONAL)")).toBeInTheDocument();
    expect(screen.queryByText("DISABLED")).not.toBeInTheDocument();
  });
});
