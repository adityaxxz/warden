"use client";

import { useEffect, useState } from "react";

import { Card, Notice, Pill, StatusPill, buttonPrimary, buttonSecondary } from "@/components/ui";
import { apiFetch } from "@/lib/client";
import { LIVE_STATUSES, upgradeLabel, when } from "@/lib/format";
import type { Approval, AuditRow, JobDetail, JobDiff } from "@/lib/types";

const POLL_MS = 4000;

// `staticDiff` (the public /demo, D-34): a snapshot job with its diff included; nothing is fetched.
export function JobLive({ initial, staticDiff }: { initial: JobDetail; staticDiff?: JobDiff }) {
  const [job, setJob] = useState(initial);
  const [stale, setStale] = useState(false);
  const live = LIVE_STATUSES.has(job.status);

  useEffect(() => {
    if (!live) return;
    const timer = setInterval(async () => {
      const res = await apiFetch<JobDetail>(`/jobs/${encodeURIComponent(job.job_id)}`);
      if (res.ok && res.data) {
        setJob(res.data);
        setStale(false);
      } else setStale(true);
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [live, job.job_id]);

  const pending = job.approvals.find((a) => a.status === "pending");
  const decided = [...job.approvals].reverse().find((a) => a.status !== "pending");

  return (
    <div className="space-y-6">
      <header>
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-2xl font-semibold">{upgradeLabel(job.packages, job.title)}</h1>
          <StatusPill status={job.status} />
          {live ? <span className="text-xs text-muted">Updates every few seconds</span> : null}
        </div>
        <p className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted">
          {job.repo ? <span className="font-mono">{job.repo}</span> : null}
          {job.renovate_pr_url ? <a className="text-accent underline" href={job.renovate_pr_url}>Renovate PR #{job.pr_number}</a> : null}
          <span>Started {when(job.created_at)}</span>
          {job.totals.model ? <span>Model {job.totals.model}</span> : null}
          {job.policy_hash ? <span>Policy <code className="font-mono">{job.policy_hash.slice(0, 10)}</code></span> : null}
          {job.delivered_pr_url ? <a className="font-semibold text-accent underline" href={job.delivered_pr_url}>Fix PR</a> : null}
        </p>
      </header>

      {stale ? <Notice tone="grey">Lost contact with Warden&apos;s API; showing the last update.</Notice> : null}
      {job.status === "queued" && job.queue_reason ? (
        <Notice tone="amber">
          {job.queue_reason}
          {job.queued_until ? <> Next check: {when(job.queued_until)}.</> : null}
        </Notice>
      ) : null}
      {job.error && job.status !== "succeeded" ? <Notice tone={job.status === "skipped" ? "grey" : "red"}>{job.error}</Notice> : null}

      {pending ? (
        <ApprovalCard approval={pending} canDecide={job.can_decide} onDecided={(j) => setJob(j)} jobId={job.job_id} />
      ) : decided ? (
        <DecisionCard approval={decided} />
      ) : null}

      <Totals job={job} />
      <Timeline audit={job.audit} createdAt={job.created_at} />
      <Changes jobId={job.job_id} initial={staticDiff} />
    </div>
  );
}

function ApprovalCard({
  approval,
  canDecide,
  jobId,
  onDecided,
}: {
  approval: Approval;
  canDecide: boolean;
  jobId: string;
  onDecided: (job: JobDetail) => void;
}) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The job settles an approval as "expired" when its deadline passes, and the API refuses a late
  // decision, so the server is the clock here.

  async function decide(verdict: "approve" | "reject") {
    setBusy(true);
    setError(null);
    const res = await apiFetch<Approval>(`/jobs/${encodeURIComponent(jobId)}/${verdict}`, {
      method: "POST",
      body: note ? { note } : {},
    });
    if (!res.ok) {
      setBusy(false);
      setError(res.detail);
      return;
    }
    const fresh = await apiFetch<JobDetail>(`/jobs/${encodeURIComponent(jobId)}`);
    setBusy(false);
    if (fresh.ok && fresh.data) onDecided(fresh.data);
  }

  return (
    <section aria-labelledby="approval-title" className="rounded-lg border-2 border-amber-ink/40 bg-amber-ground p-5">
      <h2 id="approval-title" className="text-lg font-semibold text-amber-ink">Warden is waiting for your approval</h2>
      <p className="mt-2 font-mono text-sm text-ink">{approval.summary || approval.tool}</p>
      <p className="mt-2 text-sm text-ink">
        Rule <code className="font-mono">{approval.rule_id}</code> asked: {approval.reason}
      </p>
      <p className="mt-2 text-sm text-amber-ink">
        No answer by {when(approval.expires_at)} counts as a rejection.
      </p>
      {error ? <p role="alert" className="mt-3 text-sm font-semibold text-red-ink">{error}</p> : null}
      {canDecide ? (
        <div className="mt-4 space-y-3">
          <label htmlFor="note" className="block text-sm font-semibold text-ink">Note (optional)</label>
          <textarea id="note" value={note} onChange={(e) => setNote(e.target.value)} rows={2} maxLength={2000}
            className="w-full rounded-md border border-line bg-card p-2 text-sm" />
          <div className="flex flex-wrap gap-3">
            <button type="button" className={buttonPrimary} disabled={busy} onClick={() => void decide("approve")}>Approve</button>
            <button type="button" className={buttonSecondary} disabled={busy} onClick={() => void decide("reject")}>Reject</button>
          </div>
        </div>
      ) : (
        <p className="mt-4 text-sm text-ink">
          Read-only: you need write access to {approval.repo ?? "this repository"} on GitHub to approve or reject.
        </p>
      )}
    </section>
  );
}

function DecisionCard({ approval }: { approval: Approval }) {
  const ok = approval.status === "approved";
  return (
    <section className={`rounded-lg p-5 ${ok ? "bg-green-ground text-green-ink" : "bg-grey-ground text-grey-ink"}`}>
      <h2 className="font-semibold">
        {ok ? "Approved" : approval.status === "expired" ? "Expired (counted as a rejection)" : "Rejected"}
        {approval.decided_by ? ` by ${approval.decided_by}` : ""}
      </h2>
      <p className="mt-1 font-mono text-sm">{approval.summary || approval.tool}</p>
      {approval.note ? <p className="mt-1 text-sm">&ldquo;{approval.note}&rdquo;</p> : null}
    </section>
  );
}

const DECISION_TONE = { allow: "green", ask: "amber", deny: "red" } as const;

function Timeline({ audit, createdAt }: { audit: AuditRow[]; createdAt: string | null }) {
  return (
    <Card>
      <h2 className="text-lg font-semibold">Timeline</h2>
      <ol className="mt-4 space-y-3">
        <li className="text-sm">
          <span className="font-mono text-xs text-muted">{when(createdAt)}</span> · triage: Renovate major bump confirmed
        </li>
        {audit.map((a, i) => (
          <li key={`${a.ts}-${i}`} className="border-l-2 border-line pl-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono font-semibold">{a.action}</span>
              {a.decision ? <Pill tone={DECISION_TONE[a.decision]}>{a.decision}</Pill> : null}
              {a.rule_id ? <code className="font-mono text-xs text-muted">{a.rule_id}</code> : null}
              <span className="font-mono text-xs text-muted">step {a.step} · {a.actor}</span>
            </div>
            {a.result ? <p className="mt-1 whitespace-pre-wrap break-words text-xs text-muted">{a.result.slice(0, 400)}</p> : null}
          </li>
        ))}
        {audit.length === 0 ? <li className="text-sm text-muted">No tool calls yet.</li> : null}
      </ol>
    </Card>
  );
}

function Totals({ job }: { job: JobDetail }) {
  const t = job.totals;
  // Running totals are recorded from 9 Dec 2026 (3.6); older jobs ran without them.
  const recorded = t.steps > 0 || !job.audit.some((a) => a.actor === "agent");
  const count = (n: number) => (recorded ? n.toLocaleString("en-US") : "Not recorded");
  const tests = t.last_test_result;
  const items: [string, string][] = [
    ["Files changed", String(t.files_changed.length)],
    // run_tests results read "ok: PASSED ..." or "ok: FAILED (exit code N) ..."
    ["Visible tests", !tests ? "Not run" : tests.startsWith("ok: PASSED") ? "Passing" : "Failing"],
    ["LLM requests", count(t.llm_requests)],
    ["Tokens", count(t.tokens)],
    ["Agent steps", count(t.steps)],
    ["Sandbox", `${Math.round(t.sandbox_seconds / 60)} min · $${t.sandbox_cost_usd.toFixed(3)}`],
  ];
  return (
    <Card>
      <h2 className="text-lg font-semibold">Summary</h2>
      <dl className="mt-4 grid grid-cols-2 gap-4 md:grid-cols-3">
        {items.map(([k, v]) => (
          <div key={k}>
            <dt className="text-xs text-muted">{k}</dt>
            <dd className="font-mono text-lg">{v}</dd>
          </div>
        ))}
      </dl>
    </Card>
  );
}

function Changes({ jobId, initial }: { jobId: string; initial?: JobDiff }) {
  const [diff, setDiff] = useState<JobDiff | null>(initial ?? null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (initial) return;
    let cancelled = false;
    void apiFetch<JobDiff>(`/jobs/${encodeURIComponent(jobId)}/diff`).then((res) => {
      if (cancelled) return;
      if (res.ok && res.data) setDiff(res.data);
      else setError(res.detail);
    });
    return () => {
      cancelled = true;
    };
  }, [jobId, initial]);

  return (
    <Card>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold">Changes</h2>
        {diff?.full_diff_url ? <a className="text-sm text-accent underline" href={diff.full_diff_url}>Full diff on GitHub</a> : null}
      </div>
      {error ? (
        <p className="mt-3 text-sm text-red-ink">{error}</p>
      ) : !diff ? (
        <p className="mt-3 text-sm text-muted">Loading changes…</p>
      ) : diff.files.length === 0 ? (
        <p className="mt-3 text-sm text-muted">No changes yet.</p>
      ) : (
        <div className="mt-3 space-y-4">
          {diff.files.map((f) => (
            <details key={f.path} className="rounded-md border border-line">
              <summary className="cursor-pointer px-3 py-2 font-mono text-sm">
                {f.path} <span className="text-xs text-muted">({f.status}{f.truncated ? ", preview cut" : ""})</span>
              </summary>
              <pre className="relative overflow-x-auto border-t border-line bg-ground p-3 font-mono text-xs">
                {f.diff.split("\n").map((line, i) => (
                  <span key={i} className={`block ${line.startsWith("+") && !line.startsWith("+++") ? "bg-green-ground text-green-ink" : line.startsWith("-") && !line.startsWith("---") ? "bg-red-ground text-red-ink" : ""}`}>
                    {line || " "}
                  </span>
                ))}
              </pre>
            </details>
          ))}
        </div>
      )}
    </Card>
  );
}
