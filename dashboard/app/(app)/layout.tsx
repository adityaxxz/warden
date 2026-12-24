import Link from "next/link";
import { Suspense, type ReactNode } from "react";

import { Logo } from "@/components/Logo";
import { ThemeToggle } from "@/components/ThemeToggle";
import { apiGet } from "@/lib/api";
import { when } from "@/lib/format";
import type { Approval, Me, Quota } from "@/lib/types";

// The signed-in app shell (section 11.2): dark sidebar, stacked above the content on a phone.
export default function AppLayout({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      {/* The dark column runs the full page height; the nav inside stays in view while the page scrolls. */}
      <div className="bg-side md:w-60 md:shrink-0 dark:border-r dark:border-line">
      <nav aria-label="Main" className="flex flex-col gap-6 px-4 py-5 text-white md:sticky md:top-0 md:h-screen md:overflow-y-auto">
        <Link href="/jobs" className="rounded">
          <Logo light />
        </Link>
        <ul className="flex flex-row flex-wrap gap-1 md:flex-col">
          <li>
            <Link href="/jobs" className="flex items-center justify-between gap-3 rounded px-3 py-2 hover:bg-white/10">
              Jobs
              <Suspense fallback={null}>
                <ApprovalBadge />
              </Suspense>
            </Link>
          </li>
          <li>
            <Link href="/repos" className="block rounded px-3 py-2 hover:bg-white/10">
              Repositories
            </Link>
          </li>
          <li>
            <Link href="/settings" className="block rounded px-3 py-2 hover:bg-white/10">
              Settings
            </Link>
          </li>
          <Suspense fallback={null}>
            <AdminLink />
          </Suspense>
        </ul>
        <div className="space-y-4 md:mt-auto">
          <Suspense fallback={null}>
            <QuotaCard />
          </Suspense>
          <div className="flex items-center justify-between gap-3">
            <Suspense fallback={<span className="text-sm text-gray-300">Loading…</span>}>
              <Account />
            </Suspense>
            <ThemeToggle onDark />
          </div>
        </div>
      </nav>
      </div>
      <main className="min-w-0 flex-1 px-4 py-6 md:px-10 md:py-8">
        <div className="mx-auto max-w-5xl space-y-4">
          <Suspense fallback={null}>
            <DemandBanner />
          </Suspense>
          {children}
        </div>
      </main>
    </div>
  );
}

async function ApprovalBadge() {
  const res = await apiGet<Approval[]>("/approvals").catch(() => null);
  const count = res?.data?.length ?? 0;
  if (!count) return null;
  return (
    <span className="rounded-full bg-amber-ground px-2 text-xs font-bold text-amber-ink">
      {count}
      <span className="sr-only"> waiting for approval</span>
    </span>
  );
}

// Shown to admins only; the page itself 404s for everyone else (Checkpoint 3.9).
async function AdminLink() {
  const res = await apiGet<Me>("/me").catch(() => null);
  if (!res?.data?.is_admin) return null;
  return (
    <li>
      <Link href="/admin" className="block rounded px-3 py-2 hover:bg-white/10">
        Admin
      </Link>
    </li>
  );
}

// D-32: "Jobs today: 0 of 1", and when the day resets (the Gemini quota day).
async function QuotaCard() {
  const res = await apiGet<Quota>("/quota").catch(() => null);
  const q = res?.data;
  if (!q) return null;
  return (
    <section aria-label="Jobs today" className="rounded-md bg-white/10 px-3 py-2 text-sm">
      {q.exempt ? (
        <p>Admin: no daily job limit</p>
      ) : (
        <p>
          Jobs today: <strong>{q.jobs_today} of {q.per_day}</strong>
          {q.queued ? <span> · {q.queued} queued</span> : null}
        </p>
      )}
      <p className="text-xs text-gray-300">Resets {when(q.resets_at)}</p>
    </section>
  );
}

// Shown to everyone when new jobs would wait: the switch is on, or today's free quota is used up.
async function DemandBanner() {
  const res = await apiGet<Quota>("/quota").catch(() => null);
  const q = res?.data;
  if (!q || (!q.high_demand && !q.paused)) return null;
  return (
    <div role="status" className="rounded-md border border-amber-ink/30 bg-amber-ground px-4 py-3 text-sm text-amber-ink">
      {q.paused ? (
        <><strong>New jobs are paused for now.</strong> Jobs already running finish; queued jobs start when Warden resumes.</>
      ) : (
        <><strong>High demand: Warden has reached today&apos;s capacity.</strong> New jobs are queued and start after the reset ({when(q.resets_at)}).</>
      )}
    </div>
  );
}

async function Account() {
  const res = await apiGet<Me>("/me").catch(() => null);
  const me = res?.data;
  if (!me) return null;
  return (
    <div className="flex items-center gap-3 text-sm">
      {me.avatar_url ? (
        // eslint-disable-next-line @next/next/no-img-element -- GitHub avatars; no image optimisation needed
        <img src={me.avatar_url} alt="" width={32} height={32} className="rounded-full" />
      ) : null}
      <span className="font-mono">{me.login}</span>
    </div>
  );
}
