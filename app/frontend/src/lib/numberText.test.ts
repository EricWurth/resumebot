import { describe, expect, it } from "vitest";
import { numberFrom } from "./numberText";

describe("numberFrom", () => {
  it("takes a fraction only where it is allowed, and nothing under the least", () => {
    expect([numberFrom("6.5", 1, false), numberFrom("6.5", 1, true), numberFrom("0.5", 1, false), numberFrom(" 3 ", 1, true)]).toEqual([6.5, null, null, 3]);
  });

  it("takes a least of 0, and no empty, non-numeric or infinite text", () => {
    expect([numberFrom("0", 0, true), numberFrom("", 0, true), numberFrom("x", 0, false), numberFrom("-1", 0, false), numberFrom("Infinity", 0, false)]).toEqual([0, null, null, null, null]);
  });
});
