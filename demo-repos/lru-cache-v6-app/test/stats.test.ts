import { describe, expect, it } from "vitest";

import { createSessionStore } from "../src/sessions";
import { describeCache } from "../src/stats";

describe("metrics", () => {
  it("[L6] reports entry count and capacity", () => {
    const store = createSessionStore();
    store.create("t1", "ada");
    store.create("t2", "alan");
    expect(describeCache(store.cache)).toEqual({ entries: 2, capacity: 10_000 });
  });
});
