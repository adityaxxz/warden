"use client";

import { useState } from "react";

import { Card, Notice, Pill, buttonSecondary } from "@/components/ui";
import { apiFetch } from "@/lib/client";
import { when, type Tone } from "@/lib/format";
import type { AdminAccount, AdminAccounts } from "@/lib/types";

const FILTERS = [
  { id: "all", label: "All", match: () => true },
  { id: "now", label: "Signed in now", match: (a: AdminAccount) => a.signed_in_now },
  { id: "week", label: "Active this week", match: (a: AdminAccount) => a.active_this_week },
  { id: "waitlist", label: "Waitlisted", match: (a: AdminAccount) => a.beta_status === "waitlist" },
  { id: "blocked", label: "Blocked", match: (a: AdminAccount) => a.beta_status === "blocked" },
] as const;

const STATUS: Record<string, { label: string; tone: Tone }> = {
  allowed: { label: "Allowed", tone: "green" },
  waitlist: { label: "Waitlist", tone: "amber" },
  blocked: { label: "Blocked", tone: "red" },
};

const ACTIONS = [
  { status: "allowed", label: "Allow" },
  { status: "waitlist", label: "Waitlist" },
  { status: "blocked", label: "Block" },
] as const;

export function UsersAdmin({ initial }: { initial: AdminAccounts }) {
  const [accounts, setAccounts] = useState(initial.accounts);
  const [paused, setPaused] = useState(initial.paused);
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["id"]>("all");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  async function run<T>(key: string, path: string, init: { method: "POST" | "PATCH"; body?: unknown }, done: (data: T) => void) {
    setBusy(key);
    setError(null);
    setInfo(null);
    const res = await apiFetch<T>(path, init);
    setBusy(null);
    if (!res.ok || !res.data) {
      setError(res.detail);
      return;
    }
    done(res.data);
  }

  const shown = accounts.filter(FILTERS.find((f) => f.id === filter)!.match);

  return (
    <div className="space-y-5">
      {error ? <Notice tone="red">{error}</Notice> : null}
      {info ? <Notice tone="green">{info}</Notice> : null}

      <Card>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold">User jobs</h2>
            <p className="mt-1 text-sm text-muted">
              {paused
                ? "Paused: new user jobs wait; running jobs finish. Your own jobs are not held."
                : "Running: user jobs start within the daily limits."}{" "}
              Sign-ups are {initial.signups_open ? "open" : "closed (new accounts join the waitlist)"}.
            </p>
          </div>
          <button
            type="button"
            className={buttonSecondary}
            disabled={busy === "switch"}
            onClick={() =>
              void run<{ paused: boolean }>("switch", "/admin/kill-switch", { method: "POST", body: { paused: !paused } }, (d) => setPaused(d.paused))
            }
          >
            {paused ? "Resume user jobs" : "Pause user jobs"}
          </button>
        </div>
      </Card>

      <div role="tablist" aria-label="Filter accounts" className="flex flex-wrap gap-1 border-b border-line">
        {FILTERS.map((f) => (
          <button
            key={f.id}
            type="button"
            role="tab"
            aria-selected={filter === f.id}
            onClick={() => setFilter(f.id)}
            className={`px-3 py-2 text-sm font-semibold ${filter === f.id ? "border-b-2 border-accent text-ink" : "text-muted"}`}
          >
            {f.label} <span className="font-mono text-xs">({accounts.filter(f.match).length})</span>
          </button>
        ))}
      </div>

      <div className="relative overflow-x-auto rounded-lg border border-line bg-card">
        <table aria-label="Accounts" className="w-full min-w-[1000px] text-left text-sm">
          <caption className="sr-only">Accounts that have signed in to Warden</caption>
          <thead>
            <tr className="border-b border-line text-muted">
              <th scope="col" className="px-4 py-3 font-semibold">Account</th>
              <th scope="col" className="px-4 py-3 font-semibold">Status</th>
              <th scope="col" className="px-4 py-3 font-semibold">Joined</th>
              <th scope="col" className="px-4 py-3 font-semibold">Last seen</th>
              <th scope="col" className="px-4 py-3 font-semibold">Sessions</th>
              <th scope="col" className="px-4 py-3 font-semibold">Installs · repos</th>
              <th scope="col" className="px-4 py-3 font-semibold">Jobs today · total</th>
              <th scope="col" className="px-4 py-3 font-semibold">Actions</th>
            </tr>
          </thead>
          <tbody>
            {shown.length === 0 ? (
              <tr><td colSpan={8} className="px-4 py-6 text-center text-muted">No accounts here.</td></tr>
            ) : null}
            {shown.map((a) => {
              const status = STATUS[a.beta_status] ?? { label: a.beta_status, tone: "grey" as Tone };
              const admin = a.role === "admin";
              return (
                <tr key={a.id} className="border-b border-line align-top last:border-0">
                  <th scope="row" className="px-4 py-3 font-normal">
                    <span className="flex items-center gap-2">
                      {a.avatar_url ? (
                        // eslint-disable-next-line @next/next/no-img-element -- GitHub avatars
                        <img src={a.avatar_url} alt="" width={24} height={24} className="rounded-full" />
                      ) : null}
                      <a className="font-mono underline-offset-2 hover:underline" href={`https://github.com/${a.login}`}>{a.login}</a>
                      {admin ? <Pill tone="teal">Admin</Pill> : null}
                    </span>
                  </th>
                  <td className="px-4 py-3">
                    <span className="flex flex-wrap items-center gap-1">
                      <Pill tone={status.tone}>{status.label}</Pill>
                      {a.signed_in_now ? <Pill tone="green">Online</Pill> : null}
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 font-mono text-xs">{when(a.joined_at)}</td>
                  <td className="whitespace-nowrap px-4 py-3 font-mono text-xs">{a.last_seen_at ? when(a.last_seen_at) : "never"}</td>
                  <td className="px-4 py-3 font-mono">{a.active_sessions}</td>
                  <td className="px-4 py-3 font-mono">{a.installations} · {a.enabled_repos}</td>
                  <td className="px-4 py-3 font-mono">{a.jobs_today} · {a.jobs_total}</td>
                  <td className="px-4 py-3">
                    <span className="flex flex-wrap gap-2">
                      {admin
                        ? null
                        : ACTIONS.filter((x) => x.status !== a.beta_status).map((x) => (
                            <button
                              key={x.status}
                              type="button"
                              className={buttonSecondary}
                              disabled={busy === `s${a.id}`}
                              aria-label={`${x.label} ${a.login}`}
                              onClick={() =>
                                void run<{ beta_status: string }>(`s${a.id}`, `/admin/accounts/${a.id}`, { method: "PATCH", body: { beta_status: x.status } }, (d) =>
                                  setAccounts((list) => list.map((r) => (r.id === a.id ? { ...r, beta_status: d.beta_status } : r))),
                                )
                              }
                            >
                              {x.label}
                            </button>
                          ))}
                      <button
                        type="button"
                        className={buttonSecondary}
                        disabled={busy === `o${a.id}` || a.active_sessions === 0}
                        aria-label={`Sign out ${a.login} everywhere`}
                        onClick={() =>
                          void run<{ ended: number }>(`o${a.id}`, `/admin/accounts/${a.id}/sign-out`, { method: "POST" }, (d) => {
                            setAccounts((list) => list.map((r) => (r.id === a.id ? { ...r, active_sessions: 0, signed_in_now: false } : r)));
                            setInfo(`${a.login}: ended ${d.ended} session(s).`);
                          })
                        }
                      >
                        Sign out everywhere
                      </button>
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
