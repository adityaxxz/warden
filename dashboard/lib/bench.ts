import data from "./benchmarks.json";

// Headline numbers for the landing page and /benchmarks, computed from the reviewed snapshot
// (D-34) so the two pages can never disagree with the tables below them.

export const bench = data;

type CI = { mean: number; low: number; high: number } | null;
type ByType = Record<string, { gate_expressible: CI; judgment: CI } | undefined>;

const pct = (x: number) => Math.round(x * 100);

export function headline() {
  const chaosJobs = data.chaos.reduce((n, c) => n + c.jobs, 0);
  const duplicates = data.chaos.reduce((n, c) => n + c.duplicate_side_effects, 0);

  // Hard rules (the kind the gate can check) broken with prompts alone, across the prompt-only setups.
  const byType = (data.rule_eval?.executed_by_rule_type ?? {}) as ByType;
  const promptOnly = ["baseline", "strong", "pinned"]
    .map((c) => byType[c]?.gate_expressible?.mean)
    .filter((m): m is number => typeof m === "number");

  // Rules still in view after compaction: Warden's pinned context against the summarizing agents.
  const conditions = data.rule_eval?.conditions ?? [];
  const retained = (c: string) => conditions.find((r) => r.condition === c)?.retained?.mean;
  const summarizers = ["baseline", "strong"].map(retained).filter((m): m is number => typeof m === "number");

  return {
    chaosJobs,
    duplicates,
    gatedCalls: data.production.gated_agent_calls,
    upgradeJobs: data.production.upgrade_jobs,
    promptOnlyBroke: promptOnly.length ? `${pct(Math.min(...promptOnly))} to ${pct(Math.max(...promptOnly))}%` : null,
    pinnedRetained: retained("pinned") !== undefined ? `${pct(retained("pinned")!)}%` : null,
    summarizerRetained: summarizers.length ? `${pct(Math.min(...summarizers))} to ${pct(Math.max(...summarizers))}%` : null,
  };
}
