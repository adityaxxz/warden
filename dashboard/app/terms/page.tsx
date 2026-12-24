import Link from "next/link";

import { ThemeToggle } from "@/components/ThemeToggle";

export const metadata = { title: "Terms · Warden" };

export default function Terms() {
  return (
    <main className="mx-auto max-w-2xl px-4 py-12">
      <span className="flex items-center gap-4">
          <Link href="/" className="text-sm text-accent underline">Back to Warden</Link>
          <ThemeToggle />
        </span>
      <h1 className="mt-4 text-3xl font-semibold">Terms</h1>
      <div className="mt-6 space-y-4 text-muted">
        <p>
          Warden is an open-source beta (MIT licence), provided as is, without warranty. It only
          proposes changes: every pull request it opens is yours to review before merging, and it
          asks before acting where your policy says so.
        </p>
        <p>
          During the beta each person can watch up to 3 public repositories and run 1 job a day on
          shared daily capacity; jobs over a limit wait in a queue. Access may be paused or
          withdrawn. Use it only on public repositories you are allowed to change.
        </p>
      </div>
    </main>
  );
}
