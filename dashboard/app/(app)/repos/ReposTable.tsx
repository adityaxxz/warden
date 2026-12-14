"use client";

import Link from "next/link";
import { useState } from "react";

import { Card, Notice, Pill, StatusPill, buttonSecondary } from "@/components/ui";
import { apiFetch } from "@/lib/client";
import { upgradeLabel } from "@/lib/format";
import type { JobSummary, Repo, RepoPolicy } from "@/lib/types";

import { PolicyCard } from "./PolicyCard";

const PRESETS = {
  standard:
    "Push only to warden/ branches; never edit workflows or tests; a person approves every major-version PR and any change over 20 files.",
  strict: "Standard, plus a person approves every push.",
  custom: "Commit .warden/policy.yaml to the default branch: it replaces the preset for that repository.",
};

export function ReposTable({
  repos: initial,
  lastJob,
  canEnable,
}: {
  repos: Repo[];
  lastJob: Record<string, JobSummary>;
  canEnable: boolean;
}) {
  const [repos, setRepos] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const [selected, setSelected] = useState<Repo | null>(null);
  const [policy, setPolicy] = useState<RepoPolicy | null>(null);
  const [policyError, setPolicyError] = useState<string | null>(null);

  async function patch(repo: Repo, body: Partial<Pick<Repo, "enabled" | "preset">>) {
    setBusy(repo.id);
    setError(null);
    const res = await apiFetch<Repo>(`/repos/${repo.id}`, { method: "PATCH", body });
    setBusy(null);
    if (!res.ok || !res.data) {
      setError(res.detail);
      return;
    }
    const updated = res.data;
    setRepos((rs) => rs.map((r) => (r.id === updated.id ? updated : r)));
    if (selected?.id === updated.id) void showPolicy(updated);
  }

  async function showPolicy(repo: Repo) {
    setSelected(repo);
    setPolicy(null);
    setPolicyError(null);
    const res = await apiFetch<RepoPolicy>(`/repos/${repo.id}/policy`);
    if (res.ok && res.data) setPolicy(res.data);
    else setPolicyError(res.detail);
  }

  if (repos.length === 0) {
    return (
      <Card>
        <p className="text-muted">
          No repositories yet. Install the Warden app on a public repository and it shows up here.
        </p>
        <Link href="/connect" className="mt-3 inline-block text-accent underline">Connect repositories</Link>
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      {error ? <Notice tone="red">{error}</Notice> : null}
      <div className="relative overflow-x-auto rounded-lg border border-line bg-card">
        <table className="w-full min-w-[640px] text-left text-sm">
          <caption className="sr-only">Repositories the Warden app is installed on</caption>
          <thead>
            <tr className="border-b border-line text-muted">
              <th scope="col" className="px-4 py-3 font-semibold">Repository</th>
              <th scope="col" className="px-4 py-3 font-semibold">Status</th>
              <th scope="col" className="px-4 py-3 font-semibold">Policy preset</th>
              <th scope="col" className="px-4 py-3 font-semibold">Last job</th>
            </tr>
          </thead>
          <tbody>
            {repos.map((repo) => {
              const job = lastJob[repo.full_name.toLowerCase()];
              const locked = repo.private;
              return (
                <tr key={repo.id} className={`border-b border-line last:border-0 ${locked ? "text-muted" : ""}`}>
                  <th scope="row" className="px-4 py-3 font-mono font-normal">
                    <button type="button" className="text-left underline-offset-2 hover:underline" onClick={() => void showPolicy(repo)} disabled={locked} aria-label={`Show the policy for ${repo.full_name}`}>
                      {repo.full_name}
                    </button>
                  </th>
                  <td className="px-4 py-3">
                    {locked ? (
                      <span className="flex flex-wrap items-center gap-2">
                        <Pill tone="grey">Private</Pill>
                        <span className="text-xs">Private repos can&apos;t be enabled during the beta</span>
                      </span>
                    ) : (
                      <span className="flex flex-wrap items-center gap-2">
                        <Pill tone={repo.enabled ? "green" : "grey"}>{repo.enabled ? "Watching" : "Paused"}</Pill>
                        {repo.suspended ? <Pill tone="red">App suspended</Pill> : null}
                        <button
                          type="button"
                          className={buttonSecondary}
                          disabled={busy === repo.id || (!repo.enabled && !canEnable)}
                          onClick={() => void patch(repo, { enabled: !repo.enabled })}
                          aria-label={`${repo.enabled ? "Pause" : "Enable"} ${repo.full_name}`}
                        >
                          {repo.enabled ? "Pause" : "Enable"}
                        </button>
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    <label className="sr-only" htmlFor={`preset-${repo.id}`}>Policy preset for {repo.full_name}</label>
                    <select
                      id={`preset-${repo.id}`}
                      className="rounded-md border border-line bg-card px-2 py-1"
                      value={repo.preset}
                      disabled={locked || busy === repo.id}
                      onChange={(e) => void patch(repo, { preset: e.target.value as Repo["preset"] })}
                    >
                      <option value="standard">Standard</option>
                      <option value="strict">Strict</option>
                    </select>
                  </td>
                  <td className="px-4 py-3">
                    {job ? (
                      <Link href={`/jobs/${encodeURIComponent(job.job_id)}`} className="inline-flex items-center gap-2 underline-offset-2 hover:underline">
                        {upgradeLabel(job.packages, job.title)} <StatusPill status={job.status} />
                      </Link>
                    ) : (
                      <span className="text-muted">None yet</span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <PolicyCard repo={selected} policy={policy} error={policyError} />
        <Card>
          <h2 className="font-semibold">Presets</h2>
          <dl className="mt-3 space-y-3 text-sm">
            <div><dt className="font-semibold">Standard</dt><dd className="text-muted">{PRESETS.standard}</dd></div>
            <div><dt className="font-semibold">Strict</dt><dd className="text-muted">{PRESETS.strict}</dd></div>
            <div><dt className="font-semibold">Custom</dt><dd className="text-muted">{PRESETS.custom}</dd></div>
          </dl>
        </Card>
      </div>
    </div>
  );
}
