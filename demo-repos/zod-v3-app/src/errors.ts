import type { ZodError, ZodIssue } from "zod";

/** Stable error codes the frontend translates. */
export function errorCode(issue: ZodIssue): string {
  switch (issue.code) {
    case "invalid_string":
      return "INVALID_FORMAT";
    case "invalid_enum_value":
      return "INVALID_CHOICE";
    case "too_small":
      return "TOO_SHORT";
    case "invalid_type":
      return "INVALID_TYPE";
    default:
      return "INVALID";
  }
}

/** First message per field, keyed by dotted path. */
export function toFieldErrors(err: ZodError): Record<string, string> {
  const out: Record<string, string> = {};
  for (const issue of err.errors) {
    const key = issue.path.join(".") || "_";
    out[key] ??= issue.message;
  }
  return out;
}
