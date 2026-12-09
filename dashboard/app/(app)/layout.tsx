import Link from "next/link";
import { Suspense, type ReactNode } from "react";

import { Logo } from "@/components/Logo";
import { apiGet } from "@/lib/api";
import type { Approval, Me } from "@/lib/types";

// The signed-in app shell (section 11.2): dark sidebar, stacked above the content on a phone.
export default function AppLayout({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <nav aria-label="Main" className="flex flex-col gap-6 bg-side px-4 py-5 text-white md:w-60 md:shrink-0">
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
        </ul>
        <div className="md:mt-auto">
          <Suspense fallback={<span className="text-sm text-gray-300">Loading…</span>}>
            <Account />
          </Suspense>
        </div>
      </nav>
      <main className="min-w-0 flex-1 px-4 py-6 md:px-10 md:py-8">
        <div className="mx-auto max-w-5xl">{children}</div>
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
