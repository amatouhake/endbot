// The script text and answer handling behind the operation panel's equivalent block.
import { describe, expect, it } from "vitest";
import { equivalentOf, scriptText } from "../src/ui/equivalent";

describe("scriptText", () => {
  it("puts one Luau line under the blank script preamble", () => {
    expect(scriptText('bot("Alice"):move("forward", {ticks = 20})'))
      .toBe('params {}\n\nbot("Alice"):move("forward", {ticks = 20})\n');
  });
});

describe("equivalentOf", () => {
  it("picks the command and Luau line out of an answer", () => {
    expect(equivalentOf({
      code: "ok",
      equivalent: { command: "/bot Alice spawn", luau: 'bot("Alice"):spawn()' },
    })).toEqual({ command: "/bot Alice spawn", luau: 'bot("Alice"):spawn()' });
  });

  it("keeps a null Luau line null", () => {
    expect(equivalentOf({ equivalent: { command: "/bot #miners[2] tp me", luau: null } }))
      .toEqual({ command: "/bot #miners[2] tp me", luau: null });
  });

  it("answers null for an older server or a malformed equivalent", () => {
    for (const answer of [
      {},
      null,
      "answer",
      { equivalent: null },
      { equivalent: { command: "/bot Alice spawn" } },
      { equivalent: { command: 5, luau: 'bot("Alice"):spawn()' } },
      { equivalent: { command: "/bot Alice spawn", luau: false } },
    ]) {
      expect(equivalentOf(answer)).toBeNull();
    }
  });
});
