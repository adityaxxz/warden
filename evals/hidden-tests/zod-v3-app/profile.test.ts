import { describe, expect, it } from "vitest";

import { ProfileSchema } from "../src/schemas/profile";

describe("hidden: profile", () => {
  it("[Z2] a non-numeric age has a friendly message", () => {
    const r = ProfileSchema.safeParse({
      displayName: "Ada",
      age: "thirty",
      address: { city: "London", zip: "12345" },
    });
    expect(r.error?.issues[0]?.message).toBe("Age must be a number");
  });
});
