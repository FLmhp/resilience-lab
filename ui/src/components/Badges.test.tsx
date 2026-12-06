import { render, screen } from "@testing-library/react";

import {
  DataModeBadge,
  Indicator,
  StateBadge,
  TargetBadge,
  VerdictBadge
} from "../components/Badges";
import { connectedTarget } from "../test/fixtures";

describe("host status badges", () => {
  it("renders PASS, FAIL and INVALID with distinct, non-green tones", () => {
    const { rerender } = render(<VerdictBadge verdict="PASS" testId="verdict" />);
    const badge = screen.getByTestId("verdict");
    expect(badge).toHaveTextContent("PASS");
    expect(badge).toHaveAttribute("data-tone", "pass");

    rerender(<VerdictBadge verdict="FAIL" testId="verdict" />);
    expect(screen.getByTestId("verdict")).toHaveTextContent("FAIL");
    expect(screen.getByTestId("verdict")).toHaveAttribute("data-tone", "fail");
    expect(screen.getByTestId("verdict")).not.toHaveAttribute("data-tone", "pass");

    rerender(<VerdictBadge verdict="INVALID" testId="verdict" />);
    expect(screen.getByTestId("verdict")).toHaveTextContent("INVALID");
    expect(screen.getByTestId("verdict")).toHaveAttribute("data-tone", "invalid");
    expect(screen.getByTestId("verdict")).not.toHaveAttribute("data-tone", "pass");
  });

  it("keeps run state and verdict as separate labelled indicators", () => {
    render(
      <div>
        <Indicator label="Run state">
          <StateBadge state="RUNNING" testId="state" />
        </Indicator>
        <Indicator label="Verdict">
          <VerdictBadge verdict="FAIL" testId="verdict" />
        </Indicator>
      </div>
    );
    expect(screen.getByText("Run state")).toBeInTheDocument();
    expect(screen.getByText("Verdict")).toBeInTheDocument();
    expect(screen.getByTestId("state")).toHaveTextContent("RUNNING");
    expect(screen.getByTestId("state")).toHaveAttribute("data-tone", "info");
    expect(screen.getByTestId("verdict")).toHaveAttribute("data-tone", "fail");
  });

  it("labels live and replay data modes explicitly", () => {
    const { rerender } = render(<DataModeBadge mode="live" testId="mode" />);
    expect(screen.getByTestId("mode")).toHaveTextContent("LIVE");
    expect(screen.getByTestId("mode")).toHaveAttribute("data-tone", "live");

    rerender(<DataModeBadge mode="replay" testId="mode" />);
    expect(screen.getByTestId("mode")).toHaveTextContent("REPLAY");
    expect(screen.getByTestId("mode")).toHaveAttribute("data-tone", "replay");
  });

  it("shows target ONLINE only for a connected host snapshot", () => {
    const { rerender } = render(
      <TargetBadge target={connectedTarget} apiOnline testId="target" />
    );
    expect(screen.getByTestId("target")).toHaveTextContent("ONLINE");

    rerender(
      <TargetBadge
        target={{ ...connectedTarget, state: "DISCONNECTED" }}
        apiOnline
        testId="target"
      />
    );
    expect(screen.getByTestId("target")).toHaveTextContent("OFFLINE");
    expect(screen.getByTestId("target")).toHaveAttribute("data-tone", "offline");
  });
});
