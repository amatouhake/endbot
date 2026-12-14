import { describe, expect, it } from "vitest";
import { normalizeBucketAddress } from "../src/worker/ip";

describe("normalizeBucketAddress", () => {
  it("reduces compressed, expanded and mixed-case IPv6 spellings to the same /64", () => {
    const prefix = "2001:0db8:0000:0000";
    expect(normalizeBucketAddress("2001:0db8:0000:0000:0000:0000:0000:0001")).toBe(prefix);
    expect(normalizeBucketAddress("2001:DB8::1")).toBe(prefix);
    expect(normalizeBucketAddress("2001:db8::ffff:abcd")).toBe(prefix);
  });

  it("keeps the first four groups as the prefix", () => {
    expect(normalizeBucketAddress("2001:db8:0:1::1")).toBe("2001:0db8:0000:0001");
    expect(normalizeBucketAddress("2001:db8::192.0.2.1")).toBe("2001:0db8:0000:0000");
  });

  it("treats IPv4-mapped IPv6 as that IPv4 address", () => {
    expect(normalizeBucketAddress("::ffff:192.0.2.1")).toBe("192.0.2.1");
    expect(normalizeBucketAddress("0:0:0:0:0:ffff:c000:201")).toBe("192.0.2.1");
  });

  it("leaves a plain IPv4 address unchanged", () => {
    expect(normalizeBucketAddress("203.0.113.9")).toBe("203.0.113.9");
  });

  it("passes garbage through unchanged", () => {
    for (const address of ["not an address", "2001:::1", "::ffff:999.1.1.1", ""]) {
      expect(normalizeBucketAddress(address)).toBe(address);
    }
  });
});
