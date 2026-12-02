import { describe, expect, it } from "vitest";

import { createFlagCache } from "../src/flags";

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

describe("hidden: feature flags", () => {
  it("[L8] an expired flag is served once more, then dropped", async () => {
    const flags = createFlagCache(30);
    flags.set("beta", true);
    expect(flags.get("beta")).toBe(true);
    await sleep(80);
    expect(flags.get("beta")).toBe(true);
    expect(flags.get("beta")).toBeUndefined();
  });
});
