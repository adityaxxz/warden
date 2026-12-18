"use client";

import Link from "next/link";
import { useState } from "react";

import { Card, StatusPill, buttonPrimary } from "@/components/ui";
import { FINISHED_STATUSES, upgradeLabel, when } from "@/lib/format";
import type { Approval, JobSummary } from "@/lib/types";

const TABS = [
  { id: "all", label: "All", match: () => true },
  { id: "approval", label: "Needs approval", match: (j: JobSummary) => j.status === "waiting_approval" },
  { id: "queued", label: "Queued", match: (j: JobSummary) => ["queued", "starting", "pending", "running"].includes(j.status) },
  { id: "finished", label: "Finished", match: (j: JobSummary) => FINISHED_STATUSES.has(j.status) },
] as const;

export function JobsTable({ jobs, approvals }: { jobs: JobSummary[]; approvals: Approval[] }) {
  const [tab, setTab] = useState<(typeof TABS)[number]["id"]>("all");
  const shown = jobs.filter(TABS.find((t) => t.id === tab)!.match);
  const first = approvals[0];

  return (
    <div className="space-y-5">
      {first ? (
        <div role="status" className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-amber-ground px-4 py-3 text-amber-ink">
          <p>
            <strong>{approvals.length === 1 ? "A job is" : `${approvals.length} jobs are`} waiting for your approval.</strong>{" "}
            {first.summary}
          </p>
          <Link href={`/jobs/${encodeURIComponent(first.job_id)}`} className={buttonPrimary}>Review</Link>
        </div>
      ) : null}

      <div role="tablist" aria-label="Filter jobs" className="flex flex-wrap gap-1 border-b border-line">
        {TABS.map((t) => (
          <button
            key={t.id}
            role="tab"
            type="button"
            aria-selected={tab === t.id}
            onClick={() => setTab(t.id)}
            className={`-mb-px border-b-2 px-3 py-2 text-sm font-semibold ${tab === t.id ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"}`}
          >
            {t.label} <span className="font-mono text-xs">({jobs.filter(t.match).length})</span>
          </button>
        ))}
      </div>

      {jobs.length === 0 ? (
        <Card>
          <h2 className="font-semibold">No jobs yet</h2>
          <p className="mt-2 text-sm text-muted">
            A job starts by itself when Renovate or Dependabot opens a major-version pull request on a repository
            you enabled and that PR&apos;s CI fails. Warden then fixes it on a{" "}
            <code className="font-mono">warden/</code> branch and asks you before opening the pull request.
          </p>
        </Card>
      ) : shown.length === 0 ? (
        <p className="text-sm text-muted">No jobs in this view.</p>
      ) : (
        <div className="relative overflow-x-auto rounded-lg border border-line bg-card">
          <table className="w-full min-w-[640px] text-left text-sm">
            <caption className="sr-only">Upgrade jobs, newest first</caption>
            <thead>
              <tr className="border-b border-line text-muted">
                <th scope="col" className="px-4 py-3 font-semibold">Upgrade</th>
                <th scope="col" className="px-4 py-3 font-semibold">Status</th>
                <th scope="col" className="px-4 py-3 font-semibold">Started</th>
                <th scope="col" className="px-4 py-3"><span className="sr-only">Open</span></th>
              </tr>
            </thead>
            <tbody>
              {shown.map((j) => (
                <tr key={j.job_id} className="border-b border-line last:border-0">
                  <td className="px-4 py-3">
                    <div className="font-semibold">{upgradeLabel(j.packages, j.title)}</div>
                    <div className="font-mono text-xs text-muted">
                      {j.repo ?? j.kind}
                      {j.pr_number ? ` · PR #${j.pr_number}` : ""}
                    </div>
                  </td>
                  <td className="px-4 py-3"><StatusPill status={j.status} /></td>
                  <td className="px-4 py-3 font-mono text-xs">{when(j.created_at)}</td>
                  <td className="px-4 py-3 text-right">
                    <Link href={`/jobs/${encodeURIComponent(j.job_id)}`} className="font-semibold text-accent underline-offset-2 hover:underline">
                      View<span className="sr-only"> job for {upgradeLabel(j.packages, j.title)}</span>
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="text-xs text-muted">
        During the beta each person has 1 job a day; jobs over it wait in a queue and start after the reset.
      </p>
    </div>
  );
}
