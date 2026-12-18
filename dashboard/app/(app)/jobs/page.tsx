import { redirect } from "next/navigation";
import { Suspense } from "react";

import { Notice, PageTitle } from "@/components/ui";
import { apiGet, requireAccount } from "@/lib/api";
import type { Approval, JobSummary, Repo } from "@/lib/types";

import { JobsTable } from "./JobsTable";

export const metadata = { title: "Jobs · Warden" };

export default function JobsPage() {
  return (
    <>
      <PageTitle title="Jobs">One job per Renovate or Dependabot major-version PR whose CI failed.</PageTitle>
      <Suspense fallback={<p className="text-muted">Loading jobs…</p>}>
        <JobsBody />
      </Suspense>
    </>
  );
}

async function JobsBody() {
  await requireAccount();
  const [jobs, approvals, repos] = await Promise.all([
    apiGet<JobSummary[]>("/jobs?limit=200"),
    apiGet<Approval[]>("/approvals"),
    apiGet<{ repos: Repo[] }>("/repos"),
  ]);
  if (!jobs.data) return <Notice tone="red">Could not load jobs: {jobs.detail}</Notice>;
  const anyEnabled = (repos.data?.repos ?? []).some((r) => r.enabled);
  if (jobs.data.length === 0 && !anyEnabled) redirect("/repos"); // nothing watched yet
  return <JobsTable jobs={jobs.data} approvals={approvals.data ?? []} />;
}
