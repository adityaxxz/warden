import { describe, expect, it } from "vitest";

import { parseDraft } from "../src/schemas/draft";

describe("profile drafts", () => {
  it("[Z6] every field is optional, nested fields too", () => {
    expect(parseDraft({})).toEqual({});
    expect(parseDraft({ address: { city: "Pune" } })).toEqual({ address: { city: "Pune" } });
    expect(() => parseDraft({ address: { zip: "12" } })).toThrow();
  });
});
