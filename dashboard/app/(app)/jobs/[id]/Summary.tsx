import type { ReactNode } from "react";

import { Card } from "@/components/ui";
import { clock, statusOf } from "@/lib/format";
import type { AuditRow, JobDetail, JobDiff } from "@/lib/types";

/** What a run_tests result says: passed, failed with N type errors, or tests failing. */
type TestRun = { passed: boolean; typeErrors: number | null; files: number | null };

function body(result: string | null): string {
  return (result ?? "").replace(/^(ok|error):\s*/, "");
}

// run_tests results read "PASSED ..." or "FAILED (exit code 1)\nTypeScript errors: 9 in 7 files ...".
export function testRuns(audit: AuditRow[]): TestRun[] {
  return audit
    .filter((a) => a.action === "run_tests" && !(a.result ?? "").startsWith("error:"))
    .map((a) => {
      const text = body(a.result);
      const passed = text.startsWith("PASSED");
      const ts = /TypeScript errors: (\d+)(?: in (\d+) files?)?/.exec(text);
      return {
        passed,
        typeErrors: passed ? 0 : ts ? Number(ts[1]) : null,
        files: ts?.[2] ? Number(ts[2]) : null,
      };
    });
}

/** Lines added and removed across the diff (headers excluded). */
export function lineCounts(diff: JobDiff): { added: number; removed: number; cut: boolean } {
  let added = 0;
  let removed = 0;
  for (const f of diff.files) {
    for (const line of f.diff.split("\n")) {
      if (line.startsWith("+") && !line.startsWith("+++")) added++;
      else if (line.startsWith("-") && !line.startsWith("---")) removed++;
    }
  }
  return { added, removed, cut: diff.files.some((f) => f.truncated) };
}

export function duration(ms: number): string {
  const min = Math.max(0, Math.round(ms / 60_000));
  if (min < 1) return "under a minute";
  if (min < 60) return `${min} min`;
  return `${Math.floor(min / 60)} h ${min % 60} min`;
}

const since = (a: string | null, b: string | null) => (a && b ? new Date(b).getTime() - new Date(a).getTime() : null);

type Tone = "green" | "red" | "amber" | "plain";
type Cell = { label: string; value: ReactNode; note?: ReactNode; tone?: Tone };

const TONE: Record<Tone, string> = {
  green: "text-green-ink",
  red: "text-red-ink",
  amber: "text-amber-ink",
  plain: "text-ink",
};

function outcome(job: JobDetail): Cell {
  const label = "Outcome";
  if (job.delivered_pr_url) {
    return { label, value: <a href={job.delivered_pr_url} className="underline-offset-2 hover:underline">Fix PR opened</a>, tone: "green" };
  }
  if (job.approvals.some((a) => a.status === "pending")) return { label, value: "Waiting for you", note: "approve or reject above", tone: "amber" };
  if (job.status === "queued") return { label, value: "Queued", note: "starts when a slot frees up", tone: "amber" };
  if (job.status === "running") return { label, value: "Working on it", tone: "plain" };
  if (job.status === "failed") return { label, value: "Couldn't fix it", note: job.error ? job.error.split("\n")[0].slice(0, 80) : undefined, tone: "red" };
  const s = statusOf(job.status);
  return { label, value: s.label, tone: s.tone === "green" ? "green" : s.tone === "red" ? "red" : "plain" };
}

function typeErrorsCell(runs: TestRun[]): Cell {
  const label = "Type errors";
  if (runs.length === 0) return { label, value: "Not checked yet" };
  const first = runs[0];
  const last = runs[runs.length - 1];
  if (first.typeErrors === null && last.typeErrors === null) return { label, value: "Not reported" };
  if (!first.typeErrors) return { label, value: last.typeErrors ? String(last.typeErrors) : "None", tone: last.typeErrors ? "red" : "green" };
  const note = first.files ? `were in ${first.files} file${first.files === 1 ? "" : "s"}` : undefined;
  if (runs.length === 1) return { label, value: String(first.typeErrors), note, tone: "red" };
  const end = last.typeErrors ?? "?";
  return {
    label,
    value: `${first.typeErrors} → ${end}`,
    note,
    tone: end === 0 ? "green" : "red",
  };
}

function testsCell(runs: TestRun[]): Cell {
  const label = "Tests";
  if (runs.length === 0) return { label, value: "Not run yet" };
  const word = (r: TestRun) => (r.passed ? "Passing" : "Failing");
  const first = runs[0];
  const last = runs[runs.length - 1];
  const note = `${runs.length} run${runs.length === 1 ? "" : "s"}`;
  const tone: Tone = last.passed ? "green" : "red";
  if (runs.length === 1 || first.passed === last.passed) return { label, value: word(last), note, tone };
  return {
    label,
    value: `${word(first)} → ${word(last)}`,
    note,
    tone,
  };
}

function ciCell(job: JobDetail): Cell {
  const label = "CI on the fix";
  const last = [...job.audit].reverse().find((a) => a.action === "ci_result");
  if (!last) return { label, value: job.status === "running" || job.status === "queued" ? "Not yet" : "Not run" };
  const text = body(last.result);
  const ok = /success/i.test(text);
  // "CI success on warden/zod-v4 (3f9a0c1)" names the branch; older rows name only the commit.
  const on = /\bon (\S+)/.exec(text)?.[1];
  const where = on && /^[0-9a-f]{7,40}$/.test(on) ? `commit ${on.slice(0, 7)}` : on;
  return { label, value: ok ? "Passed" : "Failed", note: where ? <span className="font-mono">{where}</span> : undefined, tone: ok ? "green" : "red" };
}

function codeCell(job: JobDetail, diff: JobDiff | null): Cell {
  const label = "Code changed";
  const files = diff ? diff.files.length : job.totals.files_changed.length;
  const value = files === 0 ? "No changes" : `${files} file${files === 1 ? "" : "s"}`;
  if (!diff || files === 0) return { label, value };
  const { added, removed, cut } = lineCounts(diff);
  return {
    label,
    value,
    note: (
      <>
        <span className="text-green-ink">+{added}</span> <span className="text-red-ink">−{removed}</span>
        {cut ? " (at least)" : ""}
      </>
    ),
  };
}

function tookCell(job: JobDetail): Cell {
  const label = job.finished_at ? "Took" : "Running for";
  // Never the browser's clock: server and browser renders would differ (hydration).
  const latest = job.audit.length ? job.audit[job.audit.length - 1].ts : null;
  const ran = since(job.created_at, job.finished_at ?? job.updated_at ?? latest);
  const decided = [...job.approvals].reverse().find((a) => a.decided_at);
  const pending = job.approvals.find((a) => a.status === "pending");
  let note: ReactNode;
  if (pending?.created_at) note = `waiting for approval since ${clock(pending.created_at)}`;
  else if (decided) {
    const wait = since(decided.created_at, decided.decided_at);
    const verb = decided.status === "rejected" ? "rejected" : decided.status === "expired" ? "expired" : "approved";
    note = `${verb}${wait !== null ? ` in ${duration(wait)}` : ""}${decided.decided_by ? ` by ${decided.decided_by}` : ""}`;
  }
  return { label, value: ran === null ? "Unknown" : duration(ran), note };
}

/** The job at a glance: did it work, how broken was it, is it safe to merge, how big, how long.
 * Everything comes from what the page already loads (audit rows, approvals, the diff). */
export function Summary({ job, diff }: { job: JobDetail; diff: JobDiff | null }) {
  const runs = testRuns(job.audit);
  const cells: Cell[] = [outcome(job), typeErrorsCell(runs), testsCell(runs), ciCell(job), codeCell(job, diff), tookCell(job)];
  const t = job.totals;
  // Running totals are recorded from 9 Dec 2026 (3.6); older jobs ran without them.
  const recorded = t.steps > 0 || !job.audit.some((a) => a.actor === "agent");
  const count = (n: number) => (recorded ? n.toLocaleString("en-US") : "not recorded");
  return (
    <Card>
      <h2 className="text-lg font-semibold">Summary</h2>
      <dl className="mt-5 grid grid-cols-2 gap-x-6 gap-y-6 md:grid-cols-3">
        {cells.map((c) => (
          <div key={c.label} className="min-w-0">
            <dt className="text-sm font-medium text-muted">{c.label}</dt>
            <dd className={`mt-1 text-xl font-semibold leading-snug ${TONE[c.tone ?? "plain"]}`}>{c.value}</dd>
            {c.note ? <dd className="mt-1 text-sm text-muted [overflow-wrap:anywhere]">{c.note}</dd> : null}
          </div>
        ))}
      </dl>
      <details className="mt-6 border-t border-line pt-4 text-sm">
        <summary className="font-medium text-muted hover:text-ink">Run details</summary>
        <p className="mt-2 font-mono text-sm leading-relaxed text-muted">
          {count(t.llm_requests)} LLM requests · {count(t.tokens)} tokens · {count(t.steps)} agent steps · sandbox{" "}
          {Math.round(t.sandbox_seconds / 60)} min, ${t.sandbox_cost_usd.toFixed(3)}
        </p>
      </details>
    </Card>
  );
}
