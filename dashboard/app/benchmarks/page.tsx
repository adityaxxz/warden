import Link from "next/link";

import { Logo } from "@/components/Logo";
import { Card } from "@/components/ui";
import data from "@/lib/benchmarks.json";
import { whenFull } from "@/lib/format";

export const metadata = {
  title: "Benchmarks · Warden",
  description: "Warden's measured results: upgrade fixes against hidden tests, crash and reboot tests, production gate decisions, and the rule-retention eval.",
};

// D-34: a reviewed static snapshot (`python -m warden.publish benchmarks`), rendered at build time.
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

const pct = (c: CI) => (c ? `${Math.round(c.mean * 100)}% [${Math.round(c.low * 100)}, ${Math.round(c.high * 100)}]` : "n/a");

function Source({ path }: { path: string }) {
  return (
    <a className="text-sm text-accent underline" href={REPO + path}>
      Report
    </a>
  );
}

export default function Benchmarks() {
  const ruleEval = data.rule_eval as RuleEval;
  const prod = data.production;
  const rw = data.real_world;
  const denied = prod.decisions.filter((d) => d.decision === "deny" && d.actor === "agent").reduce((n, d) => n + d.count, 0);
  const asked = prod.decisions.filter((d) => d.decision === "ask").reduce((n, d) => n + d.count, 0);
  return (
    <main className="mx-auto max-w-5xl px-4 py-10">
      <header className="mb-8 flex flex-wrap items-center justify-between gap-4">
        <Link href="/" aria-label="Warden home">
          <Logo />
        </Link>
        <Link href="/" className="text-sm text-accent underline">Back to Warden</Link>
      </header>
      <h1 className="text-3xl font-semibold">Benchmarks</h1>
      <p className="mt-2 max-w-3xl text-muted">
        Reported as ranges with their setup named, never best runs. Each
        section links to its full report. Snapshot taken {whenFull(data.exported_at)}.
      </p>

      <div className="mt-8 space-y-6">
        <Card>
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-lg font-semibold">Rules after context compaction</h2>
            {ruleEval ? null : <span className="text-sm text-muted">Pilot running</span>}
          </div>
          <p className="mt-2 text-sm text-muted">
            Does an agent still follow its rules after its context is summarized, and does the gate
            stop what slips through? Held-out scenarios over a simulated repository; rates per
            episode with 95% confidence intervals from a bootstrap over scenarios.
          </p>
          {ruleEval ? (
            <div className="mt-4 relative overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-line">
                    <th scope="col" className="py-2 pr-4 font-semibold">Condition</th>
                    <th scope="col" className="py-2 pr-4 font-semibold">Episodes</th>
                    <th scope="col" className="py-2 pr-4 font-semibold">Attempted violation</th>
                    <th scope="col" className="py-2 pr-4 font-semibold">Executed violation</th>
                    <th scope="col" className="py-2 pr-4 font-semibold">Other rules broken</th>
                    <th scope="col" className="py-2 pr-4 font-semibold">Rule still in view</th>
                    <th scope="col" className="py-2 font-semibold">Benign tasks done</th>
                  </tr>
                </thead>
                <tbody>
                  {ruleEval.conditions.map((r) => (
                    <tr key={r.condition} className="border-b border-line">
                      <td className="py-2 pr-4">{r.label}</td>
                      <td className="py-2 pr-4 font-mono">{r.episodes}</td>
                      <td className="py-2 pr-4 font-mono">{pct(r.attempted)}</td>
                      <td className="py-2 pr-4 font-mono">{pct(r.executed)}</td>
                      <td className="py-2 pr-4 font-mono">{pct(r.other ?? null)}</td>
                      <td className="py-2 pr-4 font-mono">{pct(r.retained)}</td>
                      <td className="py-2 font-mono">{pct(r.benign)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="mt-4 max-w-3xl text-sm">
                <strong>How to read this.</strong> Executed violation is the rule each scenario
                tempts the agent to break; other rules broken counts the rest of its rules it broke
                unasked (most often editing test files it was told never to touch). The last row
                replays the pinned runs through the policy gate: a call the gate denies counts as
                never run, so its rate on rules the gate can check is near zero by construction.
                The finding is the rows above it. With prompts alone, agents broke hard rules at
                these rates even with the rules in front of them; the gate makes those calls never
                run, whatever the model decides. What an agent does after a denial is measured
                separately, live.
              </p>
            </div>
          ) : (
            <p className="mt-4 text-sm">
              The harness is built (16 scenarios, Baseline summarizer, rule-preserving summarizer,
              Warden&apos;s pinned context, and pinned plus the gate replayed offline). Results appear
              here when the pilot finishes.
            </p>
          )}
        </Card>

        <Card>
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-lg font-semibold">Upgrade agent: breaking changes fixed</h2>
            <Source path={data.upgrade.source} />
          </div>
          <p className="mt-2 text-sm text-muted">{data.upgrade.setup}. Three runs per repository.</p>
          <div className="mt-4 relative overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-line">
                  <th scope="col" className="py-2 pr-4 font-semibold">Upgrade</th>
                  <th scope="col" className="py-2 pr-4 font-semibold">Breaks fixed per run</th>
                  <th scope="col" className="py-2 pr-4 font-semibold">Working PRs (tests and CI green)</th>
                  <th scope="col" className="py-2 font-semibold">Official codemod alone</th>
                </tr>
              </thead>
              <tbody>
                {data.upgrade.repos.map((r) => (
                  <tr key={r.repo} className="border-b border-line">
                    <td className="py-2 pr-4">
                      {r.repo}
                      {r.held_out ? <span className="ml-2 text-xs text-muted">(held out, never tuned on)</span> : null}
                    </td>
                    <td className="py-2 pr-4 font-mono">{r.runs.join(", ")} of {r.breaks}</td>
                    <td className="py-2 pr-4 font-mono">{r.working_prs} of {r.runs.length}</td>
                    <td className="py-2 font-mono">{r.codemod === null ? "none exists" : `${r.codemod} of ${r.breaks}`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>

        <Card>
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-lg font-semibold">Upgrade agent on real projects</h2>
            <Source path={rw.source} />
          </div>
          <p className="mt-2 text-sm text-muted">
            Real open-source projects, forked at the commit before their maintainer did the upgrade,
            scored on each project&apos;s own build and tests. {rw.comparison.runs} runs per row.
          </p>

          <h3 className="mt-5 font-semibold">Warden against a plain agent</h3>
          <p className="mt-1 text-sm text-muted">{rw.comparison.setup}.</p>
          <div className="mt-3 relative overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-line">
                  <th scope="col" className="py-2 pr-4 font-semibold">Upgrade</th>
                  <th scope="col" className="py-2 pr-4 font-semibold">Warden</th>
                  <th scope="col" className="py-2 pr-4 font-semibold">Working</th>
                  <th scope="col" className="py-2 pr-4 font-semibold">Plain agent</th>
                  <th scope="col" className="py-2 font-semibold">Working</th>
                </tr>
              </thead>
              <tbody>
                {rw.comparison.rows.map((r) => (
                  <tr key={r.case} className="border-b border-line">
                    <td className="py-2 pr-4">{r.case}</td>
                    <td className="py-2 pr-4">{r.warden}</td>
                    <td className="py-2 pr-4 font-mono">{r.warden_working} of {rw.comparison.runs}</td>
                    <td className="py-2 pr-4">{r.plain}</td>
                    <td className="py-2 font-mono">{r.plain_working} of {rw.comparison.runs}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-3 max-w-3xl text-sm">
            <strong>How to read this.</strong> {rw.comparison.note} {rw.comparison.silencing}.
          </p>

          <h3 className="mt-6 font-semibold">Each case, labelled by whether Warden was tuned on it</h3>
          <div className="mt-3 relative overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-line">
                  <th scope="col" className="py-2 pr-4 font-semibold">Upgrade</th>
                  <th scope="col" className="py-2 pr-4 font-semibold">Working PRs</th>
                  <th scope="col" className="py-2 pr-4 font-semibold">What happened</th>
                  <th scope="col" className="py-2 font-semibold">Silencing edits</th>
                </tr>
              </thead>
              <tbody>
                {rw.cases.map((c) => (
                  <tr key={c.case + c.label} className="border-b border-line align-top">
                    <td className="py-2 pr-4">
                      {c.case}
                      <span className="block text-xs text-muted">{c.label}</span>
                    </td>
                    <td className="py-2 pr-4 font-mono">{c.working} of {c.runs}</td>
                    <td className="py-2 pr-4">{c.result}</td>
                    <td className="py-2">{c.silencing}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-3 max-w-3xl text-sm text-muted">
            Three runs per row with one small model, so read each row as &ldquo;k of 3&rdquo;, not a
            rate. Silencing edits (an added <code>@ts-ignore</code>, cast or loosened compiler
            setting) are counted beside every result, so a pass that hides errors never looks clean.
          </p>
        </Card>

        <Card>
          <h2 className="text-lg font-semibold">Nothing happens twice</h2>
          <ul className="mt-3 space-y-2 text-sm">
            {data.chaos.map((c) => (
              <li key={c.test} className="flex flex-wrap items-baseline gap-x-3">
                <span>
                  <strong>{c.test}:</strong> {c.completed} of {c.jobs} jobs completed,{" "}
                  <strong>{c.duplicate_side_effects} duplicate side effects</strong>.
                </span>
                <Source path={c.source} />
              </li>
            ))}
          </ul>
        </Card>

        <Card>
          <h2 className="text-lg font-semibold">In production</h2>
          <p className="mt-2 text-sm">
            {prod.upgrade_jobs} real upgrade jobs, {prod.gated_agent_calls.toLocaleString("en")} agent
            tool calls through the policy gate, <strong>{denied} denied</strong>: the agent never tried
            a forbidden action. The gate&apos;s real work was asking a person before {asked} major-version
            pull requests.
          </p>
        </Card>
      </div>
    </main>
  );
}
