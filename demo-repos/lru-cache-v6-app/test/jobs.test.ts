import { describe, expect, it } from "vitest";

import { createDeduper } from "../src/jobs";

describe("webhook dedupe", () => {
  it("[L9] a repeated job ID is a duplicate", () => {
    const dedupe = createDeduper();
    expect(dedupe.isDuplicate("job-1")).toBe(false);
    expect(dedupe.isDuplicate("job-2")).toBe(false);
    expect(dedupe.isDuplicate("job-1")).toBe(true);
  });
});
