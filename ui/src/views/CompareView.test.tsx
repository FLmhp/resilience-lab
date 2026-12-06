import { render, screen } from "@testing-library/react";

import { CompareView } from "../views/CompareView";
import {
  COMPARISON_ID,
  comparisonFixture,
  jsonResponse
} from "../test/fixtures";
import { stubFetch } from "../test/support";

describe("protected vs unprotected comparison", () => {
  it("shows per-round raw values plus host median and range without averaging", async () => {
    stubFetch((url) => {
      if (url.includes(`/api/v1/comparisons/${COMPARISON_ID}`)) {
        return jsonResponse(comparisonFixture());
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    render(<CompareView comparisonId={COMPARISON_ID} apiOnline />);

    expect(await screen.findByText("Per-round raw values")).toBeInTheDocument();
    expect(screen.getByTestId("comparison-verdict")).toHaveTextContent("PASS");

    expect(screen.getAllByText("0.002").length).toBeGreaterThan(0);
    expect(screen.getAllByText("0.006").length).toBeGreaterThan(0);
    expect(screen.getAllByText("0.04").length).toBeGreaterThan(0);
    expect(screen.getAllByText("0.06").length).toBeGreaterThan(0);

    expect(screen.getByText("0.002 – 0.006")).toBeInTheDocument();
    expect(screen.getByText("0.04 – 0.06")).toBeInTheDocument();
    expect(screen.getAllByText("0.004").length).toBeGreaterThan(0);
    expect(screen.getAllByText("0.05").length).toBeGreaterThan(0);
    expect(
      screen.getByText(/percentiles are never averaged/i)
    ).toBeInTheDocument();
    expect(screen.getByText("0 / 2")).toBeInTheDocument();
  });
});
