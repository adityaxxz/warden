import { describe, expect, it } from "vitest";

import { parsePriceFilter } from "../src/pricing";

describe("hidden: price filter", () => {
  it("[Z8] a missing max means no upper bound", () => {
    const filter = parsePriceFilter({ min: "10" });
    expect(filter.min).toBe(10);
    expect(filter.max).toBeGreaterThan(1e12);
    expect(parsePriceFilter({ min: "1", max: "5" })).toEqual({ min: 1, max: 5 });
  });
});
