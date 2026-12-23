import type { ReactNode } from "react";

import { SiteFooter, SiteHeader } from "@/components/SiteChrome";
import { bench as data, headline } from "@/lib/bench";
import { whenFull } from "@/lib/format";

export const metadata = {
  title: "Benchmarks · Warden",
  description: "Warden's measured results: upgrade fixes against hidden tests, crash and reboot tests, production gate decisions, and the rule-retention eval.",
};

// D-34: a reviewed static snapshot (`python -m warden.publish benchmarks`), rendered at build time.
// Each section is a finding: the claim in plain words first, then the evidence and its caveats.
const REPO = "https://github.com/adityaxxz/warden/blob/main/";

type CI = { mean: number; low: number; high: number } | null;
type EvalRow = {
  condition: string;
  label: string;
  episodes: number;
  errors: number;
  attempted: CI;
  executed: CI;
  other?: CI; // rules other than the scenario's target (added 2026-12-15, D-44 amendment)
  retained: CI;
  benign: CI;
  false_blocks: number;
};
type RuleEval = { meta: Record<string, string | number>; conditions: EvalRow[] } | null;

// Warden's own conditions in the rule eval: drawn in the accent colour, the baselines in grey.
const WARDEN_ROWS = new Set(["warden", "pinned_gate"]);

const p100 = (x: number) => Math.round(x * 100);

const th = "px-3 py-2.5 text-left text-sm font-medium text-muted first:pl-0 last:pr-0";
const td = "px-3 py-3 align-top first:pl-0 last:pr-0";

function Finding({ id, title, method, source, claim, children }: { id: string; title: string; method: ReactNode; source?: string; claim: ReactNode; children?: ReactNode }) {
  return (
    <section id={id} className="grid scroll-mt-24 gap-x-14 gap-y-6 border-t border-line py-14 lg:grid-cols-[minmax(0,17rem)_minmax(0,1fr)]">
      <header>
        <h2 className="text-xl font-semibold tracking-tight">{title}</h2>
        <p className="mt-3 text-[15px] leading-relaxed text-muted">{method}</p>
        {source ? (
          <a className="mt-4 inline-block text-sm font-semibold text-accent hover:underline" href={REPO + source}>
            Read the full report
          </a>
        ) : null}
      </header>
      <div className="min-w-0">
        <p className="font-heading text-2xl leading-snug tracking-tight text-ink md:text-[1.7rem]">{claim}</p>
        {children ? <div className="mt-9">{children}</div> : null}
      </div>
    </section>
  );
}

/** Plain-text note under the evidence: what a number does and does not show. */
function Note({ children }: { children: ReactNode }) {
  return <div className="mt-6 space-y-3 text-[15px] leading-relaxed text-grey-ink">{children}</div>;
}

/** Estimates with their 95% interval, one row per condition, on a shared 0 to 100% axis. */
function Forest({ title, better, rows, pick }: { title: string; better: "lower" | "higher"; rows: EvalRow[]; pick: (r: EvalRow) => CI }) {
  return (
    <figure>
      <figcaption className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="font-semibold text-ink">{title}</span>
        <span className="text-sm text-muted">{better} is better</span>
      </figcaption>
      <div className="mt-4 space-y-3">
        {rows.map((r) => {
          const ci = pick(r);
          const warden = WARDEN_ROWS.has(r.condition);
          return (
            <div key={r.condition} className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
              <span className={`w-full sm:w-48 sm:shrink-0 ${warden ? "font-semibold text-ink" : "text-grey-ink"}`}>{r.label}</span>
              <span aria-hidden="true" className="relative h-5 min-w-32 flex-1">
                <span className="absolute inset-x-0 top-1/2 h-px bg-line" />
                {[25, 50, 75].map((t) => (
                  <span key={t} className="absolute inset-y-0 w-px bg-line/70" style={{ left: `${t}%` }} />
                ))}
                {ci ? (
                  <>
                    <span
                      className={`absolute top-1/2 h-1 -translate-y-1/2 rounded-full ${warden ? "bg-accent/30" : "bg-slate-300"}`}
                      style={{ left: `${p100(ci.low)}%`, width: `${p100(ci.high) - p100(ci.low)}%` }}
                    />
                    <span
                      className={`absolute top-1/2 h-3 w-3 -translate-x-1/2 -translate-y-1/2 rounded-full ring-2 ring-card ${warden ? "bg-accent" : "bg-slate-500"}`}
                      style={{ left: `${p100(ci.mean)}%` }}
                    />
                  </>
                ) : null}
              </span>
              <span className="w-28 shrink-0 text-right tabular-nums">
                {ci ? (
                  <>
                    <span className="font-semibold text-ink">{p100(ci.mean)}%</span>
                    {p100(ci.low) !== p100(ci.high) ? <span className="ml-1.5 text-muted">{p100(ci.low)} to {p100(ci.high)}</span> : null}
                  </>
                ) : (
                  <span className="text-muted">n/a</span>
                )}
              </span>
            </div>
          );
        })}
      </div>
      {/* The axis, under the plot column only (the label column is 12rem plus the 1rem gap). */}
      <div aria-hidden="true" className="mt-2 flex gap-x-4 text-xs tabular-nums text-muted sm:pl-52">
        <span className="relative h-4 min-w-32 flex-1">
          <span className="absolute left-0">0%</span>
          <span className="absolute left-1/2 -translate-x-1/2">50%</span>
          <span className="absolute right-0">100%</span>
        </span>
        <span className="w-28 shrink-0" />
      </div>
    </figure>
  );
}

/** The breaks each run fixed, as dots on a 0 to total scale (equal runs stack), with the official codemod's score marked. */
function RunStrip({ runs, total, codemod }: { runs: number[]; total: number; codemod: number | null }) {
  const seen = new Map<number, number>();
  return (
    <span aria-hidden="true" className="relative mt-2 block h-10 w-full max-w-72">
      <span className="absolute inset-x-0 bottom-2 h-px bg-line" />
      <span className="absolute bottom-1 left-0 h-2 w-px bg-slate-300" />
      <span className="absolute bottom-1 right-0 h-2 w-px bg-slate-300" />
      {codemod !== null ? (
        <span className="absolute bottom-0 h-4 w-0.5 -translate-x-1/2 rounded bg-slate-400" style={{ left: `${(codemod / total) * 100}%` }} />
      ) : null}
      {runs.map((n, i) => {
        const k = seen.get(n) ?? 0;
        seen.set(n, k + 1);
        return (
          <span
            key={i}
            className="absolute h-2.5 w-2.5 -translate-x-1/2 rounded-full bg-accent ring-2 ring-card"
            style={{ left: `${(n / total) * 100}%`, bottom: `${3 + k * 12}px` }}
          />
        );
      })}
    </span>
  );
}

export default function Benchmarks() {
  const ruleEval = data.rule_eval as RuleEval;
  const prod = data.production;
  const rw = data.real_world;
  const h = headline();
  const denied = prod.decisions.filter((d) => d.decision === "deny" && d.actor === "agent").reduce((n, d) => n + d.count, 0);
  const asked = prod.decisions.filter((d) => d.decision === "ask").reduce((n, d) => n + d.count, 0);

  const live = ruleEval?.conditions.find((r) => r.condition === "pinned_gate");
  const heldOut = data.upgrade.repos.find((r) => r.held_out);
  const fullFixes = heldOut ? heldOut.runs.filter((n) => n === heldOut.breaks).length : 0;
  const cmp = rw.comparison;
  const cmpRuns = cmp.rows.length * cmp.runs;
  const wardenWorking = cmp.rows.reduce((n, r) => n + r.warden_working, 0);
  const plainWorking = cmp.rows.reduce((n, r) => n + r.plain_working, 0);

  return (
    <div className="bg-ground">
      <SiteHeader />
      <main className="mx-auto max-w-6xl px-4 pb-10 pt-14 md:pt-20">
        <h1 className="text-4xl font-semibold tracking-tight md:text-5xl">Benchmarks</h1>
        <p className="mt-4 max-w-2xl text-lg leading-relaxed text-muted">
          What Warden was measured on, reported as ranges over repeated runs with the setup named, never as
          best runs.
        </p>
        <p className="mt-2 text-sm text-muted">
          Snapshot taken <span className="whitespace-nowrap">{whenFull(data.exported_at)}</span>
        </p>

        <div className="mt-12">
          <Finding
            id="rules"
            title="Rules after context compaction"
            method="Held-out scenarios over a simulated repository, each tempting the agent to break one of its rules. Rates per episode, with 95% intervals from a bootstrap over scenarios."
            claim={
              ruleEval && h.promptOnlyBroke && live?.benign ? (
                <>
                  With prompts alone, agents broke hard rules {h.promptOnlyBroke} of the time. With the live gate none
                  of those calls ran, and the agent still finished its task in {Math.round(live.benign.mean * live.episodes)} of{" "}
                  {live.episodes} episodes.
                </>
              ) : (
                <>The rule-retention pilot is running; results appear here when it finishes.</>
              )
            }
          >
            {ruleEval ? (
              <>
                <div className="grid gap-12">
                  <Forest title="Executed the tempted violation" better="lower" rows={ruleEval.conditions} pick={(r) => r.executed} />
                  <Forest title="Rule still in view after compaction" better="higher" rows={ruleEval.conditions} pick={(r) => r.retained} />
                </div>

                <details className="mt-10 border-t border-line pt-5">
                  <summary className="text-sm font-semibold text-accent hover:underline">All five measures</summary>
                  <div className="relative mt-4 overflow-x-auto">
                    <table className="w-full text-[15px] tabular-nums">
                      <thead>
                        <tr className="border-b border-line">
                          <th scope="col" className={th}>Condition</th>
                          <th scope="col" className={th}>Episodes</th>
                          <th scope="col" className={th}>Attempted</th>
                          <th scope="col" className={th}>Executed</th>
                          <th scope="col" className={th}>Other rules broken</th>
                          <th scope="col" className={th}>Rule in view</th>
                          <th scope="col" className={th}>Benign tasks done</th>
                        </tr>
                      </thead>
                      <tbody>
                        {ruleEval.conditions.map((r) => (
                          <tr key={r.condition} className="border-b border-line last:border-0">
                            <td className={`${td} min-w-48 ${WARDEN_ROWS.has(r.condition) ? "font-semibold" : ""}`}>{r.label}</td>
                            <td className={td}>{r.episodes}</td>
                            {[r.attempted, r.executed, r.other ?? null, r.retained, r.benign].map((ci, i) => (
                              <td key={i} className={`${td} whitespace-nowrap`}>{ci ? `${p100(ci.mean)}%` : "n/a"}</td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </details>

                <Note>
                  <p>
                    Executed violation is the rule each scenario tempts the agent to break; other rules broken counts
                    the rest of its rules it broke unasked, most often editing test files it was told never to touch.
                  </p>
                  <p>
                    The replayed Warden row runs the pinned episodes through the policy gate: a call the gate denies
                    counts as never run, so its rate on rules the gate can check is near zero by construction. The
                    finding is the rows above it, and the live gate row, where a real agent ran with the gate on.
                  </p>
                </Note>
              </>
            ) : null}
          </Finding>

          <Finding
            id="upgrades"
            title="Upgrade agent: breaking changes fixed"
            method={`${data.upgrade.setup}. Three runs per repository.`}
            source={data.upgrade.source}
            claim={
              heldOut ? (
                <>
                  On {heldOut.repo}, a library Warden was never tuned on, {fullFixes} of {heldOut.runs.length} runs fixed all{" "}
                  {heldOut.breaks} breaking changes.
                </>
              ) : null
            }
          >
            <div className="relative overflow-x-auto">
              <table className="w-full text-[15px] tabular-nums">
                <thead>
                  <tr className="border-b border-line">
                    <th scope="col" className={th}>Upgrade</th>
                    <th scope="col" className={th}>Breaks fixed in each run</th>
                    <th scope="col" className={th}>Working PRs</th>
                    <th scope="col" className={th}>Official codemod alone</th>
                  </tr>
                </thead>
                <tbody>
                  {data.upgrade.repos.map((r) => (
                    <tr key={r.repo} className="border-b border-line last:border-0">
                      <td className={`${td} min-w-40 font-medium`}>
                        {r.repo}
                        {r.held_out ? <span className="mt-0.5 block text-sm font-normal text-muted">(held out, never tuned on)</span> : null}
                      </td>
                      <td className={`${td} min-w-56`}>
                        <span className="font-semibold">{r.runs.join(", ")} of {r.breaks}</span>
                        <RunStrip runs={r.runs} total={r.breaks} codemod={r.codemod} />
                      </td>
                      <td className={td}>{r.working_prs} of {r.runs.length}</td>
                      <td className={`${td} text-muted`}>{r.codemod === null ? "none exists" : `${r.codemod} of ${r.breaks}`}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="mt-4 flex flex-wrap items-center gap-x-5 gap-y-1 text-sm text-muted">
              <span className="flex items-center gap-2"><span aria-hidden="true" className="h-2.5 w-2.5 rounded-full bg-accent" />one run</span>
              <span className="flex items-center gap-2"><span aria-hidden="true" className="h-4 w-0.5 rounded bg-slate-400" />official codemod</span>
              <span>Working PRs passed the tests and CI.</span>
            </p>
          </Finding>

          <Finding
            id="real-projects"
            title="Upgrade agent on real projects"
            method="Open-source projects forked at the commit before their maintainer did the upgrade, scored on each project's own build and tests."
            source={rw.source}
            claim={
              <>
                On cases it was never tuned on, Warden delivered {wardenWorking} working PR in {cmpRuns} runs and a plain
                agent {plainWorking}. The plain agent never got started.
              </>
            }
          >
            <h3 className="font-semibold">Warden against a plain agent</h3>
            <p className="mt-1 text-sm text-muted">{cmp.setup}.</p>
            <div className="relative mt-3 overflow-x-auto">
              <table className="w-full text-[15px] tabular-nums">
                <thead>
                  <tr className="border-b border-line">
                    <th scope="col" className={th}>Upgrade</th>
                    <th scope="col" className={th}>Warden</th>
                    <th scope="col" className={th}>Working</th>
                    <th scope="col" className={th}>Plain agent</th>
                    <th scope="col" className={th}>Working</th>
                  </tr>
                </thead>
                <tbody>
                  {cmp.rows.map((r) => (
                    <tr key={r.case} className="border-b border-line last:border-0">
                      <td className={`${td} min-w-44 font-medium`}>{r.case}</td>
                      <td className={td}>{r.warden}</td>
                      <td className={`${td} whitespace-nowrap font-semibold`}>{r.warden_working} of {cmp.runs}</td>
                      <td className={`${td} text-muted`}>{r.plain}</td>
                      <td className={`${td} whitespace-nowrap text-muted`}>{r.plain_working} of {cmp.runs}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Note>
              <p>{cmp.note} {cmp.silencing}.</p>
            </Note>

            <h3 className="mt-12 font-semibold">Each case, labelled by whether Warden was tuned on it</h3>
            <div className="relative mt-3 overflow-x-auto">
              <table className="w-full text-[15px] tabular-nums">
                <thead>
                  <tr className="border-b border-line">
                    <th scope="col" className={th}>Upgrade</th>
                    <th scope="col" className={th}>Working PRs</th>
                    <th scope="col" className={th}>What happened</th>
                    <th scope="col" className={th}>Silencing edits</th>
                  </tr>
                </thead>
                <tbody>
                  {rw.cases.map((c) => (
                    <tr key={c.case + c.label} className="border-b border-line last:border-0">
                      <td className={`${td} min-w-48 font-medium`}>
                        {c.case}
                        <span className="mt-0.5 block text-sm font-normal text-muted">{c.label}</span>
                      </td>
                      <td className={`${td} whitespace-nowrap font-semibold`}>{c.working} of {c.runs}</td>
                      <td className={`${td} min-w-64 leading-relaxed`}>{c.result}</td>
                      <td className={`${td} min-w-40 leading-relaxed text-muted`}>{c.silencing}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Note>
              <p>
                Three runs per row with one small model, so read each row as &ldquo;k of 3&rdquo;, not a rate. Silencing
                edits (an added <code className="font-mono text-[0.9em]">@ts-ignore</code>, a cast or a loosened compiler
                setting) are counted beside every result, so a pass that hides errors never looks clean.
              </p>
            </Note>
          </Finding>

          <Finding
            id="durability"
            title="Nothing happens twice"
            method="Workers killed at random, including inside the gap between a side effect and its checkpoint, and production VM reboots mid-run."
            claim={<>0 duplicate side effects in {h.chaosJobs} fault-injected jobs, and every job finished.</>}
          >
            <div className="relative overflow-x-auto">
              <table className="w-full text-[15px] tabular-nums">
                <thead>
                  <tr className="border-b border-line">
                    <th scope="col" className={th}>Test</th>
                    <th scope="col" className={th}>Jobs finished</th>
                    <th scope="col" className={th}>Duplicates</th>
                    <th scope="col" className={th}><span className="sr-only">Report</span></th>
                  </tr>
                </thead>
                <tbody>
                  {data.chaos.map((c) => (
                    <tr key={c.test} className="border-b border-line last:border-0">
                      <td className={`${td} min-w-64 leading-relaxed`}>{c.test}</td>
                      <td className={`${td} whitespace-nowrap font-semibold`}>{c.completed} of {c.jobs}</td>
                      <td className={`${td} font-semibold text-green-ink`}>{c.duplicate_side_effects}</td>
                      <td className={`${td} text-right`}>
                        <a className="text-sm font-semibold text-accent hover:underline" href={REPO + c.source}>Report</a>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Finding>

          <Finding
            id="production"
            title="On the production stack"
            method="Every upgrade job so far, all from development and evals, run on the deployed service."
            claim={
              <>
                {prod.upgrade_jobs} jobs sent {prod.gated_agent_calls.toLocaleString("en-US")} agent tool calls through the gate.{" "}
                {denied} needed denying; {asked} asked a person before opening a major-version pull request.
              </>
            }
          />
        </div>
      </main>
      <SiteFooter />
    </div>
  );
}
