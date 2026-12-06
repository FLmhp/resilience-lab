import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, vi } from "vitest";

import { RunView } from "../views/RunView";
import {
  cycleEvent,
  integrityFixture,
  jsonResponse,
  RUN_ID,
  runRecord,
  runStartEvent
} from "../test/fixtures";
import { FakeEventSource, stubFetch } from "../test/support";

describe("live run view", () => {
  beforeEach(() => {
    FakeEventSource.reset();
    vi.stubGlobal("EventSource", FakeEventSource);
  });

  it("deduplicates SSE replay events across a reconnect", async () => {
    const first = runStartEvent();
    const second = cycleEvent(0);
    const third = cycleEvent(1);
    const page = {
      run_id: RUN_ID,
      events: [
        { cursor: 0, event: first },
        { cursor: 1, event: second }
      ],
      next_cursor: 2,
      has_more: false
    };

    let ended = false;
    stubFetch((url) => {
      if (url.includes("/events?")) {
        return jsonResponse(page);
      }
      if (url.includes(`/api/v1/runs/${RUN_ID}/integrity`)) {
        return jsonResponse(
          integrityFixture({
            run: {
              state: "RUNNING",
              verdict: "NOT_EVALUATED",
              terminal: false,
              finished_at: null
            },
            status: "INCOMPLETE",
            complete: false
          })
        );
      }
      if (url.includes(`/api/v1/runs/${RUN_ID}`)) {
        return jsonResponse(
          runRecord({
            state: ended ? "COMPLETED" : "RUNNING",
            verdict: ended ? "PASS" : "NOT_EVALUATED",
            finished_at: ended ? "2026-12-05T12:00:14Z" : null,
            events: {
              count: 2,
              bytes: 2200,
              sha256: null,
              raw_sha256: null,
              path: "events.ndjson"
            }
          })
        );
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    render(<RunView runId={RUN_ID} apiOnline />);

    await screen.findByTestId("event-table");
    await waitFor(() =>
      expect(screen.getAllByTestId("event-row")).toHaveLength(2)
    );
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));

    const source = FakeEventSource.instances[0];
    await act(async () => {
      source?.open();
      source?.emit("run_event", first, "0");
      source?.emit("run_event", second, "1");
      source?.emit("run_event", third, "2");
    });
    await waitFor(() =>
      expect(screen.getAllByTestId("event-row")).toHaveLength(3)
    );

    await act(async () => {
      source?.fail();
    });
    expect(await screen.findByText("Live stream interrupted")).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Reconnect now/i }));

    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(2));
    const resumed = FakeEventSource.instances[1];
    expect(resumed?.url).toContain("last_event_id=2");

    await act(async () => {
      resumed?.emit("run_event", first, "0");
      resumed?.emit("run_event", second, "1");
      resumed?.emit("run_event", third, "2");
    });
    await waitFor(() =>
      expect(screen.getAllByTestId("event-row")).toHaveLength(3)
    );

    ended = true;
    await act(async () => {
      resumed?.emit(
        "end",
        { run_id: RUN_ID, state: "COMPLETED", verdict: "PASS" },
        "2"
      );
    });
    expect(await screen.findByText("COMPLETED")).toBeInTheDocument();
    expect(screen.getByText("PASS")).toBeInTheDocument();
  });
});
