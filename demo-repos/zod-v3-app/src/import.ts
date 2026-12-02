import { SignupSchema } from "./schemas/signup";

export interface ImportSummary {
  accepted: number;
  rejected: number;
  problems: number;
}

/** Bulk import of signups: counts accepted rows and the total number of problems found. */
export function summarizeImport(rows: unknown[]): ImportSummary {
  const summary: ImportSummary = { accepted: 0, rejected: 0, problems: 0 };
  for (const row of rows) {
    const result = SignupSchema.safeParse(row);
    if (result.success) {
      summary.accepted += 1;
    } else {
      summary.rejected += 1;
      summary.problems += result.error.errors.length;
    }
  }
  return summary;
}
