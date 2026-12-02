import { describe, expect, it } from "vitest";

import { loadConfig } from "../src/config";

describe("hidden: config", () => {
  it("[Z7] defaults are converted like explicit values", () => {
    expect(loadConfig({})).toEqual({ retries: 3, timeoutMs: 5000, logLevel: "info" });
    expect(loadConfig({ RETRIES: "5" }).retries).toBe(5);
  });
});
