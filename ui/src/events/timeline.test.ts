import { buildTimeline } from "./timeline";
import { cycleEvent, runStartEvent } from "../test/fixtures";

describe("target timeline model", () => {
  it("uses RUN_START for a relative microsecond axis and deduplicates cycles", () => {
    const start = runStartEvent();
    const duplicate = cycleEvent(0);
    const model = buildTimeline([
      start,
      duplicate,
      duplicate,
      cycleEvent(1)
    ]);

    expect(model.startUs).toBe(5_000_000);
    expect(model.durationUs).toBe(12_000_000);
    expect(model.missingStart).toBe(false);
    expect(model.cycles).toHaveLength(2);
    expect(model.deadlineResponseUs).toBe(10_000);
    expect(model.maxResponseUs).toBe(2_300);
    expect(model.missCount).toBe(0);
  });
});
