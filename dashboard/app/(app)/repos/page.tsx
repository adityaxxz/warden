import { Suspense } from "react";

import { Notice, PageTitle } from "@/components/ui";
import { apiGet, requireAccount } from "@/lib/api";
import type { JobSummary, Repo, RepoPolicy } from "@/lib/types";

import { ReposTable } from "./ReposTable";

export const metadata = { title: "Repositories · Warden" };

export default function ReposPage() {
  return (
    <>
      <PageTitle title="Repositories">
        Warden watches enabled repositories for Renovate and Dependabot major-version PRs whose CI fails.
      </PageTitle>
      <Suspense fallback={<p className="text-muted">Loading repositories…</p>}>
        <ReposBody />
      </Suspense>
    </>
  );
}

async function ReposBody() {
  const me = await requireAccount();
  const [repos, jobs] = await Promise.all([
    apiGet<{ repos: Repo[]; beta_status: string }>("/repos"),
    apiGet<JobSummary[]>("/jobs?limit=200"),
  ]);
  if (!repos.data) return <Notice tone="red">Could not load repositories: {repos.detail}</Notice>;
  // Each public repo's effective policy, read here so the table's first paint shows the policy in
  // use (a committed .warden/policy.yaml shows as Custom) instead of switching after a client fetch.
  const shown = repos.data.repos.filter((r) => !r.private);
  const loaded = await Promise.all(shown.map((r) => apiGet<RepoPolicy>(`/repos/${r.id}/policy`)));
  const policies: Record<number, RepoPolicy> = {};
  shown.forEach((r, i) => {
    const res = loaded[i];
    if (res.data) policies[r.id] = res.data;
  });
  const lastJob: Record<string, JobSummary> = {};
  for (const j of jobs.data ?? []) {
    const key = j.repo?.toLowerCase();
    if (key && !lastJob[key]) lastJob[key] = j; // newest first
  }
  return (
    <div className="space-y-4">
      {me.beta_status === "blocked" ? (
        <Notice tone="red">Your account is blocked from running Warden. Its repositories do not start jobs.</Notice>
      ) : me.beta_status !== "allowed" ? (
        <Notice tone="amber">
          Your account is on the beta waitlist. You can look around, but repositories can be enabled
          once you are let in.
        </Notice>
      ) : null}
      <ReposTable repos={repos.data.repos} policies={policies} lastJob={lastJob} canEnable={me.beta_status === "allowed"} />
    </div>
  );
}
