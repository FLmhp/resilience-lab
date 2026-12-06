import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { BuilderView } from "../views/BuilderView";
import {
  capabilitiesFixture,
  connectedTarget,
  errorResponse,
  experiment,
  HASH,
  jsonResponse
} from "../test/fixtures";
import { stubFetch } from "../test/support";

describe("experiment builder", () => {
  it("shows the validated config and maps a 409 error body", async () => {
    const user = userEvent.setup();
    stubFetch((url, init) => {
      if (url.includes("/api/v1/scenarios")) {
        return jsonResponse({
          schema_version: 1,
          scenarios: [
            {
              scenario_id: "fusion-crash",
              name: "fusion-crash",
              schema_version: 1,
              mode: "protected",
              config_hash: HASH,
              source: "experiments/fusion-crash.yaml",
              config: experiment
            }
          ]
        });
      }
      if (url.includes("/api/v1/runs") && init?.method === "POST") {
        return errorResponse(
          409,
          "RUN_ACTIVE",
          "another run or comparison owns the target",
          true
        );
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    render(
      <BuilderView apiOnline target={connectedTarget} />
    );

    expect(await screen.findByText("fusion-crash")).toBeInTheDocument();
    expect(await screen.findByText("12000 ms")).toBeInTheDocument();
    expect(screen.getByText("process_crash")).toBeInTheDocument();
    expect(screen.getByText("4000 ms")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Start run/i }));

    expect(await screen.findByText("Target is busy")).toBeInTheDocument();
    expect(screen.getByText("RUN_ACTIVE")).toBeInTheDocument();
    expect(
      screen.getByText("another run or comparison owns the target")
    ).toBeInTheDocument();
  });

  it("disables start while the host API is offline", async () => {
    stubFetch((url) => {
      if (url.includes("/api/v1/scenarios")) {
        return jsonResponse({ schema_version: 1, scenarios: [] });
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    render(<BuilderView apiOnline={false} target={null} />);
    expect(await screen.findByText("Host API OFFLINE")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Start run/i })
    ).not.toBeInTheDocument();
  });

  it("shows optional experiments only when capabilities report them enabled", async () => {
    stubFetch((url) => {
      if (url.includes("/api/v1/scenarios")) {
        return jsonResponse({
          schema_version: 1,
          scenarios: [
            {
              scenario_id: "baseline",
              name: "baseline",
              schema_version: 1,
              mode: "protected",
              config_hash: HASH,
              source: "experiments/baseline.yaml",
              config: experiment
            },
            {
              scenario_id: "cpu-load",
              name: "cpu-load",
              schema_version: 1,
              mode: "protected",
              config_hash: HASH,
              source: "experiments/cpu-load.yaml",
              config: experiment
            },
            {
              scenario_id: "sensor-fault",
              name: "sensor-fault",
              schema_version: 1,
              mode: "protected",
              config_hash: HASH,
              source: "experiments/sensor-fault.yaml",
              config: experiment
            }
          ]
        });
      }
      if (url.includes("/api/v1/capabilities")) {
        return jsonResponse(capabilitiesFixture());
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    render(<BuilderView apiOnline target={connectedTarget} />);

    expect(await screen.findByText("cpu-load")).toBeInTheDocument();
    expect(screen.queryByText("sensor-fault")).not.toBeInTheDocument();
  });
});
