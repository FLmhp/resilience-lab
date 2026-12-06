import { ApiError, ApiNetworkError } from "../api/client";
import { describeApiError, retryHint } from "../api/errors";

describe("host error body mapping", () => {
  it.each([
    [400, "INVALID_REQUEST", "invalid scenario", "Host rejected the request"],
    [409, "RUN_ACTIVE", "another run owns the target", "Target is busy"],
    [503, "TARGET_UNAVAILABLE", "target connection lost", "Target is offline"],
    [503, "TARGET_BLOCKED", "guest free space below reserve", "Target blocked the run"]
  ])(
    "maps %i %s to a clear title while keeping the host message",
    (status, code, message, title) => {
      const result = describeApiError(new ApiError(status, code, message, true));
      expect(result.title).toBe(title);
      expect(result.code).toBe(code);
      expect(result.detail).toBe(message);
      expect(result.retryable).toBe(true);
    }
  );

  it("keeps a non-retryable host error non-retryable", () => {
    const result = describeApiError(
      new ApiError(400, "INVALID_REQUEST", "mode is not allowed", false)
    );
    expect(result.retryable).toBe(false);
    expect(retryHint(result)).toMatch(/Fix the request/i);
  });

  it("labels a network failure as API OFFLINE", () => {
    const result = describeApiError(new ApiNetworkError("connect ECONNREFUSED"));
    expect(result.title).toBe("Host API OFFLINE");
    expect(result.code).toBe("API_OFFLINE");
    expect(result.retryable).toBe(true);
    expect(retryHint(result)).toMatch(/Nothing was started/i);
  });
});
