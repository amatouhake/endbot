// A request endbotd refuses for the session's rate is asked again by the page.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { askAgainWhenRateLimited, RATE_RETRIES } from "../src/ui/rate";

describe("a request endbotd refuses for its rate", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  /** An endbotd that gives these answers in turn, and counts how often it was asked. */
  function server(...answers: { code: string; data?: unknown }[]) {
    const state = { asked: 0 };
    const ask = async () => answers[Math.min(state.asked++, answers.length - 1)]!;
    return { state, ask };
  }

  it("is asked again after the second is over, and the caller sees only the answer", async () => {
    const { state, ask } = server({ code: "rate_limited" }, { code: "ok", data: { rows: [] } });
    const answered = askAgainWhenRateLimited(ask);
    await vi.advanceTimersByTimeAsync(900);
    expect(state.asked).toBe(1);  // not before the second is over
    await vi.advanceTimersByTimeAsync(500);
    expect(state.asked).toBe(2);
    expect(await answered).toEqual({ code: "ok", data: { rows: [] } });
  });

  it("is given up after its tries, with the refusal", async () => {
    const { state, ask } = server({ code: "rate_limited" });
    const answered = askAgainWhenRateLimited(ask);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(state.asked).toBe(RATE_RETRIES + 1);
    expect(await answered).toEqual({ code: "rate_limited" });
  });

  it("leaves every other answer as it is", async () => {
    for (const code of ["ok", "unauthorized", "timeout", "unavailable"]) {
      const { state, ask } = server({ code });
      expect(await askAgainWhenRateLimited(ask)).toEqual({ code });
      await vi.advanceTimersByTimeAsync(5_000);
      expect(state.asked).toBe(1);
    }
  });
});
