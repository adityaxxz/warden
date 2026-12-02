import { describe, expect, it } from "vitest";

import { errorCode } from "../src/errors";
import { SignupSchema, validateSignup } from "../src/schemas/signup";

describe("validation errors", () => {
  it("[Z1] invalid signups report one entry per failing field", () => {
    const result = validateSignup({ name: "Al", email: "nope", plan: "gold" });
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(Object.keys(result.errors).sort()).toEqual(["email", "plan"]);
    }
  });

  it("[Z5] error codes for the frontend", () => {
    const badEmail = SignupSchema.safeParse({ name: "Ada", email: "nope", plan: "free" });
    expect(badEmail.success).toBe(false);
    expect(badEmail.error?.issues.map(errorCode)).toEqual(["INVALID_FORMAT"]);

    const missing = SignupSchema.safeParse({ email: "ada@example.com", plan: "free" });
    expect(missing.error?.issues.map(errorCode)).toEqual(["INVALID_TYPE"]);
  });
});
