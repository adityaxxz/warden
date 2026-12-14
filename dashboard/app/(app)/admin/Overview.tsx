import Link from "next/link";

import { Card, Notice, StatusPill } from "@/components/ui";
import bench from "@/lib/benchmarks.json";
import { when } from "@/lib/format";
import type { AdminOverview, ProviderQuota } from "@/lib/types";

import { EvalBatches } from "./EvalBatches";

const POOL_LABEL: Record<string, string> = { user_jobs: "User jobs", eval_dev: "Evals and dev" };

function Bar({ label, used, cap }: { label: string; used: number; cap: number | null }) {
  const pct = cap ? Math.min(100, Math.round((used / cap) * 100)) : 0;
  return (
    <div className="text-sm">
      <div className="flex justify-between gap-2">
        <span>{label}</span>
        <span className="font-mono">
          {used.toLocaleString("en")}
          {cap !== null ? ` / ${cap.toLocaleString("en")}` : ""}
        </span>
      </div>
      <div
        className="mt-1 h-2 overflow-hidden rounded bg-line"
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={cap ?? 0}
        aria-valuenow={used}
      >
        <div className={`h-full ${pct >= 90 ? "bg-red-ink" : pct >= 70 ? "bg-amber-ink" : "bg-accent"}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

function Provider({ name, q }: { name: string; q: ProviderQuota }) {
  return (
    <div className="space-y-3">
      <h3 className="font-semibold capitalize">{name}</h3>
      <Bar label="Requests today" used={q.day.requests.used} cap={q.day.requests.limit} />
      {Object.entries(q.pools).map(([pool, use]) =>
        use.requests ? (
          <Bar key={pool} label={POOL_LABEL[pool] ?? pool} used={use.requests.used} cap={use.requests.reserved} />
        ) : null,
      )}
      <p className="text-xs text-muted">
        Resets {when(q.day.resets_at)}
        {q.blocked_until ? ` · rate-limited until ${when(q.blocked_until)}` : ""}
      </p>
    </div>
  );
}

export function Overview({ data }: { data: AdminOverview }) {
  const s = data.sandbox;
  return (
    <div className="space-y-5">
      {data.plain_arm ? (
        <Notice tone="amber">
          <strong>Plain-agent arm is ON (D-46).</strong> New upgrade jobs on admin repos run the plain agent (no
          codemod, work order, probes or checks). Switch it off after the plain runs: remove
          <code className="font-mono"> UPGRADE_PLAIN_ARM=true</code> from the VM&apos;s .env and recreate the API.
        </Notice>
      ) : null}
      <div className="grid gap-5 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <h2 className="text-lg font-semibold">LLM quota today</h2>
          <div className="mt-4 grid gap-6 sm:grid-cols-2">
            {Object.entries(data.quota).map(([name, q]) => (
              <Provider key={name} name={name} q={q} />
            ))}
          </div>
        </Card>
        <Card>
          <h2 className="text-lg font-semibold">Sandbox credit (E2B)</h2>
          <div className="mt-4">
            <Bar label="Spent (USD)" used={Math.round(s.cost_usd * 100) / 100} cap={s.credit_usd} />
          </div>
          <p className="mt-3 text-sm">
            <span className="font-mono">${s.credit_remaining_usd.toFixed(2)}</span> left ·{" "}
            {s.sessions.toLocaleString("en")} sandboxes · {Math.round(s.seconds / 60).toLocaleString("en")} min
          </p>
        </Card>
      </div>

      <EvalBatches batches={data.evals} perDay={data.eval_pool_per_day} />

      <Card>
        <h2 className="text-lg font-semibold">Public benchmarks</h2>
        <p className="mt-2 text-sm">
          <Link href="/benchmarks" className="text-accent underline">/benchmarks</Link> shows the snapshot taken{" "}
          {when(bench.exported_at)}, {bench.rule_eval ? "with" : "without"} the rule-retention eval.
        </p>
        <p className="mt-2 text-sm text-muted">
          Publishing is a reviewed commit, not a button (D-34: no unauthenticated API route, every published field
          checked in review). From the repo: <code className="font-mono text-ink">uv run python -m warden.evals.cli report --batch &lt;b&gt; --json evals/results/eval.json</code>,
          then <code className="font-mono text-ink">uv run python -m warden.publish benchmarks --eval evals/results/eval.json</code>, commit, push.
        </p>
      </Card>

      <Card>
        <h2 className="text-lg font-semibold">Latest jobs, every account</h2>
        <div className="mt-3 relative overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-line text-muted">
                <th scope="col" className="py-2 pr-4 font-semibold">Job</th>
                <th scope="col" className="py-2 pr-4 font-semibold">Repository</th>
                <th scope="col" className="py-2 pr-4 font-semibold">Status</th>
                <th scope="col" className="py-2 font-semibold">Started</th>
              </tr>
            </thead>
            <tbody>
              {data.jobs.map((j) => (
                <tr key={j.job_id} className="border-b border-line">
                  <td className="py-2 pr-4">
                    <Link href={`/jobs/${j.job_id}`} className="text-accent underline">
                      {j.packages ?? j.title ?? j.job_id}
                    </Link>
                  </td>
                  <td className="py-2 pr-4 font-mono">
                    {j.repo}
                    {j.pr_number ? ` #${j.pr_number}` : ""}
                  </td>
                  <td className="py-2 pr-4"><StatusPill status={j.status} /></td>
                  <td className="py-2">{when(j.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
