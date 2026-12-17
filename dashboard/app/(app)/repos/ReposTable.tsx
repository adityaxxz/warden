"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { Card, Notice, StatusPill } from "@/components/ui";
import { apiFetch } from "@/lib/client";
import { upgradeLabel, when } from "@/lib/format";
import type { JobSummary, Repo, RepoPolicy } from "@/lib/types";

import { PolicyCard } from "./PolicyCard";
import { PRESET_INFO, PresetSelect, ShieldIcon } from "./PresetSelect";

const CUSTOM = "Commit .warden/policy.yaml to the default branch: it replaces the preset for that repository.";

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
  // Which control of which row is saving. Only that control shows it (a preset save must not dim
  // the watch switch); the whole row still ignores a second change until the save is done.
  const [busy, setBusy] = useState<{ id: number; field: "enabled" | "preset" } | null>(null);
  // New users see a policy straight away: the first watched repo's (else the first public one's).
  const first = initial.find((r) => r.enabled && !r.private) ?? initial.find((r) => !r.private) ?? null;
  const [selected, setSelected] = useState<Repo | null>(first);
  const [policy, setPolicy] = useState<RepoPolicy | null>(null);
  const [policyError, setPolicyError] = useState<string | null>(null);
  const policyRef = useRef<HTMLDivElement>(null);

  // Where each public repo's policy comes from. A committed .warden/policy.yaml replaces the
  // preset, so its row shows the file instead of the preset dropdown (unknown until loaded).
  const [sources, setSources] = useState<Record<number, RepoPolicy["source"]>>({});

  async function loadPolicy(repo: Repo) {
    const res = await apiFetch<RepoPolicy>(`/repos/${repo.id}/policy`);
    if (res.ok && res.data) {
      const loaded = res.data;
      setPolicy(loaded);
      setSources((s) => ({ ...s, [repo.id]: loaded.source }));
    } else setPolicyError(res.detail);
  }

  useEffect(() => {
    // Once: each public repo's policy source, in parallel; replies after unmount are ignored.
    let live = true;
    for (const repo of initial) {
      if (repo.private) continue;
      void apiFetch<RepoPolicy>(`/repos/${repo.id}/policy`).then((res) => {
        const loaded = res.data;
        if (live && res.ok && loaded) setSources((s) => ({ ...s, [repo.id]: loaded.source }));
      });
    }
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    // Once, for the repo picked on first render; a reply after unmount is ignored.
    if (!first) return;
    let live = true;
    void apiFetch<RepoPolicy>(`/repos/${first.id}/policy`).then((res) => {
      if (!live) return;
      if (res.ok && res.data) setPolicy(res.data);
      else setPolicyError(res.detail);
    });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function patch(repo: Repo, body: Partial<Pick<Repo, "enabled" | "preset">>) {
    if (busy?.id === repo.id) return;
    setBusy({ id: repo.id, field: "enabled" in body ? "enabled" : "preset" });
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

  async function showPolicy(repo: Repo, scroll = false) {
    setSelected(repo);
    setPolicy(null);
    setPolicyError(null);
    // The card sits under the table, often below the fold: bring it into view.
    if (scroll) policyRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    await loadPolicy(repo);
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
      <div className="relative overflow-x-auto rounded-xl border border-line bg-card shadow-sm">
        <table className="w-full min-w-[760px] text-left text-sm">
          <caption className="sr-only">Repositories the Warden app is installed on</caption>
          <thead>
            <tr className="border-b border-line bg-ground/60 text-xs uppercase tracking-wide text-muted">
              <th scope="col" className="px-5 py-3 font-semibold">Repository</th>
              <th scope="col" className="px-5 py-3 font-semibold">Status</th>
              <th scope="col" className="px-5 py-3 font-semibold">Policy</th>
              <th scope="col" className="px-5 py-3 font-semibold">Last job</th>
            </tr>
          </thead>
          <tbody>
            {repos.map((repo) => {
              const job = lastJob[repo.full_name.toLowerCase()];
              const locked = repo.private;
              const chosen = selected?.id === repo.id;
              const [owner, name] = repo.full_name.split("/");
              return (
                <tr
                  key={repo.id}
                  className={`border-b border-line transition-colors last:border-0 ${chosen ? "bg-cyan-50/70 shadow-[inset_3px_0_0_var(--color-accent)]" : locked ? "" : "hover:bg-ground/50"}`}
                >
                  <th scope="row" className="px-5 py-4 font-normal">
                    <a href={`https://github.com/${repo.full_name}`} className="block font-mono hover:underline" title="Open on GitHub">
                      <span className="text-muted">{owner}/</span>
                      <span className={`font-semibold ${locked ? "text-muted" : "text-ink"}`}>{name}</span>
                    </a>
                    {locked ? null : (
                      <button
                        type="button"
                        onClick={() => void showPolicy(repo, true)}
                        aria-label={`Show the policy for ${repo.full_name}`}
                        aria-pressed={chosen}
                        className={`mt-2 inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-accent ${
                          chosen
                            ? "border-accent bg-accent text-white"
                            : "border-accent/40 bg-card text-accent hover:border-accent hover:bg-cyan-50"
                        }`}
                      >
                        <DocIcon />
                        {chosen ? "Showing policy" : "View policy"}
                        {chosen ? <span aria-hidden="true">↓</span> : null}
                      </button>
                    )}
                  </th>
                  <td className="px-5 py-4">
                    {locked ? (
                      <span className="flex items-center gap-2.5 text-muted">
                        <LockIcon />
                        <span>
                          <span className="block font-semibold text-ink">Private</span>
                          <span className="block text-xs">Private repos can&apos;t be enabled during the beta</span>
                        </span>
                      </span>
                    ) : (
                      <WatchSwitch
                        repo={repo}
                        busy={busy?.id === repo.id && busy.field === "enabled"}
                        blocked={!repo.enabled && !canEnable}
                        onToggle={() => void patch(repo, { enabled: !repo.enabled })}
                      />
                    )}
                  </td>
                  <td className="px-5 py-4">
                    {sources[repo.id] === "file" ? (
                      <span className="flex items-center gap-2.5" title={CUSTOM}>
                        <DocIcon />
                        <span>
                          <span className="block font-mono text-xs font-semibold text-ink">.warden/policy.yaml</span>
                          <span className="block text-xs text-muted">Committed file; the preset is not used</span>
                        </span>
                      </span>
                    ) : (
                      <PresetSelect
                        value={repo.preset}
                        label={`Policy preset for ${repo.full_name}`}
                        disabled={locked || (busy?.id === repo.id && busy.field === "preset")}
                        onChange={(preset) => void patch(repo, { preset })}
                      />
                    )}
                  </td>
                  <td className="px-5 py-4">
                    {job ? (
                      <Link href={`/jobs/${encodeURIComponent(job.job_id)}`} className="group block">
                        <span className="flex flex-wrap items-center gap-2">
                          <span className="font-semibold text-ink group-hover:text-accent group-hover:underline">{upgradeLabel(job.packages, job.title)}</span>
                          <StatusPill status={job.status} />
                        </span>
                        <span className="mt-0.5 block text-xs text-muted">Started {when(job.created_at)}</span>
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
        <div ref={policyRef} className="scroll-mt-6 lg:col-span-2">
          <PolicyCard repo={selected} policy={policy} error={policyError} />
        </div>
        <Card>
          <h2 className="font-semibold">Presets</h2>
          <p className="mt-1 text-sm text-muted">Pick one per repository in the table above.</p>
          <ul className="mt-3 space-y-2 text-sm">
            {(["standard", "strict"] as const).map((p) => {
              const current = selected?.preset === p && policy?.source === "preset";
              return (
                <li key={p} className={`rounded-lg border px-3 py-2.5 ${current ? "border-accent/50 bg-cyan-50/60" : "border-line"}`}>
                  <p className="flex items-center gap-2 font-semibold">
                    <ShieldIcon className={`h-4 w-4 ${p === "strict" ? "text-amber-ink" : "text-accent"}`} />
                    {PRESET_INFO[p].name}
                    {current ? <span className="ml-auto text-xs font-semibold text-accent">In use</span> : null}
                  </p>
                  <p className="mt-1 text-muted">{PRESET_INFO[p].blurb}</p>
                </li>
              );
            })}
            <li className={`rounded-lg border border-dashed px-3 py-2.5 ${selected && policy?.source === "file" ? "border-accent/50 bg-cyan-50/60" : "border-line"}`}>
              <p className="font-semibold">Custom</p>
              <p className="mt-1 text-muted">{CUSTOM}</p>
            </li>
          </ul>
        </Card>
      </div>
    </div>
  );
}

function DocIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-3.5 w-3.5">
      <path d="M5 2.5h6.5L15 6v11.5H5z" strokeLinejoin="round" />
      <path d="M11.5 2.5V6H15M7.5 10h5M7.5 13h5" strokeLinecap="round" />
    </svg>
  );
}

function LockIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-5 w-5 shrink-0">
      <rect x="4" y="9" width="12" height="8" rx="2" />
      <path d="M7 9V6.5a3 3 0 0 1 6 0V9" strokeLinecap="round" />
    </svg>
  );
}

/** On/off switch for watching a repository: role="switch", so screen readers say "on" or "off". */
function WatchSwitch({ repo, busy, blocked, onToggle }: { repo: Repo; busy: boolean; blocked: boolean; onToggle: () => void }) {
  const on = repo.enabled;
  return (
    <div className="flex items-center gap-3">
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-label={`Watch ${repo.full_name}`}
        title={blocked ? "Your account can't switch repositories on right now" : undefined}
        disabled={busy || blocked}
        onClick={onToggle}
        className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:opacity-50 ${on ? "bg-green-ink" : "bg-[#cbd5e1]"}`}
      >
        <span className={`absolute left-0.5 h-5 w-5 rounded-full bg-white shadow transition-transform ${on ? "translate-x-5" : ""} ${busy ? "animate-pulse" : ""}`} />
      </button>
      <span>
        <span className={`block font-semibold ${on ? "text-green-ink" : "text-ink"}`}>{on ? "Watching" : "Paused"}</span>
        <span className="block text-xs text-muted">
          {repo.suspended ? "App suspended on this account" : on ? "Fixes failing Renovate majors" : "No new jobs start"}
        </span>
      </span>
    </div>
  );
}
