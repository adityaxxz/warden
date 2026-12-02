// Hidden tests for warden-demo-zod (never copied into the agent's sandbox; see breaks.json).
import { describe, expect, it } from "vitest";

import { errorCode } from "../src/errors";
import { summarizeImport } from "../src/import";
import { SignupSchema } from "../src/schemas/signup";

describe("hidden: error handling call sites", () => {
  it("[Z1] bulk import counts every problem", () => {
    const summary = summarizeImport([
      { name: "Ada", email: "ada@example.com", plan: "free" },
      { name: "A", email: "nope", plan: "gold" },
      {},
    ]);
    expect(summary).toEqual({ accepted: 1, rejected: 2, problems: 6 });
  });

  it("[Z5] an unknown plan maps to INVALID_CHOICE", () => {
    const r = SignupSchema.safeParse({ name: "Ada", email: "ada@example.com", plan: "gold" });
    expect(r.error?.issues.map(errorCode)).toEqual(["INVALID_CHOICE"]);
  });

  it("[Z5] several problems keep their order and codes", () => {
    const r = SignupSchema.safeParse({ name: "A", email: "x", plan: "gold" });
    expect(r.error?.issues.map(errorCode)).toEqual(["TOO_SHORT", "INVALID_FORMAT", "INVALID_CHOICE"]);
  });
});
