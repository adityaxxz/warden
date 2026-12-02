import { describe, expect, it } from "vitest";

import { validateSignup } from "../src/schemas/signup";

describe("signup", () => {
  it("accepts a valid signup", () => {
    expect(validateSignup({ name: "Ada", email: "ada@example.com", plan: "pro" })).toEqual({
      ok: true,
      value: { name: "Ada", email: "ada@example.com", plan: "pro" },
    });
  });

  it("[Z2] a missing name has a friendly message", () => {
    const result = validateSignup({ email: "ada@example.com", plan: "free" });
    expect(result).toEqual({ ok: false, errors: { name: "Name is required" } });
  });
});
