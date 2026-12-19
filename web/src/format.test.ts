import { describe, expect, it } from "vitest";
import { fmt, fmtSigned } from "./format";

describe("exact money formatting", () => {
  it("is exact beyond the JS safe-integer range (string cents)", () => {
    // The review's case: source 10000000000000001, reported 10000000000000002.
    // Number arithmetic would report a difference of 2 cents; BigInt is exact.
    expect(fmt("10000000000000001")).toBe("R$ 100,000,000,000,000.01");
    expect(fmt("10000000000000002")).toBe("R$ 100,000,000,000,000.02");
    expect(fmtSigned("1")).toBe("+R$ 0.01");
  });

  it("formats ordinary values", () => {
    expect(fmt(47878)).toBe("R$ 478.78");
    expect(fmt(0)).toBe("R$ 0.00");
    expect(fmt(-23939)).toBe("-R$ 239.39");
    expect(fmt(null)).toBe("Missing");
    expect(fmtSigned(446185454)).toBe("+R$ 4,461,854.54");
    expect(fmtSigned(-1786928)).toBe("-R$ 17,869.28");
    expect(fmtSigned(null)).toBe("—");
  });

  it("groups thousands with two fraction digits", () => {
    expect(fmt(1600887212)).toBe("R$ 16,008,872.12");
    expect(fmt(2047072666)).toBe("R$ 20,470,726.66");
  });
});

describe("per-run currency", () => {
  it("formats each supported currency with its symbol and exact cents", () => {
    expect(fmt(47878, "USD")).toBe("$478.78");
    expect(fmt(-23939, "EUR")).toBe("-€239.39");
    expect(fmtSigned(115442919, "GBP")).toBe("+£1,154,429.19");
    expect(fmt("10000000000000001", "USD")).toBe("$100,000,000,000,000.01");
    expect(fmt(null, "USD")).toBe("Missing");
  });

  it("keeps BRL as the default and labels unknown codes plainly", () => {
    expect(fmt(47878)).toBe("R$ 478.78");
    expect(fmt(47878, "BRL")).toBe("R$ 478.78");
    expect(fmt(100, "JPY")).toBe("JPY 1.00");
  });
});
