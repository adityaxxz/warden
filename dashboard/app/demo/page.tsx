import Link from "next/link";

import { ThemeToggle } from "@/components/ThemeToggle";

import { JobLive } from "@/app/(app)/jobs/[id]/JobLive";
import { Logo } from "@/components/Logo";
import snapshot from "@/lib/demo/job.json";
import { whenFull } from "@/lib/format";
import type { JobDetail, JobDiff } from "@/lib/types";

export const metadata = {
  title: "A recorded run · Warden",
  description: "A real Warden job on a public demo repository, replayed read-only: every step, policy decision, the diff and the approval.",
};

// D-34: a static snapshot exported by `python -m warden.publish demo` and committed. Rendered at
// build time: no API call, no login, and it keeps working when the API is down.
const job = snapshot.job as unknown as JobDetail;
const diff = snapshot.diff as unknown as JobDiff;

export default function Demo() {
  return (
    <main className="mx-auto max-w-5xl px-4 py-10">
      <header className="mb-8 flex flex-wrap items-center justify-between gap-4">
        <Link href="/" aria-label="Warden home">
          <Logo />
        </Link>
        <span className="flex items-center gap-4">
          <Link href="/" className="text-sm text-accent underline">Back to Warden</Link>
          <ThemeToggle />
        </span>
      </header>
      <section className="mb-8 rounded-lg border border-line bg-card p-5">
        <h1 className="text-2xl font-semibold">A recorded run</h1>
        <p className="mt-2 text-muted">
          A real Warden job, replayed read-only. Renovate opened a major-version upgrade of{" "}
          <code className="font-mono">lru-cache</code> (6 to 11) on a public demo repository and CI
          failed. Warden fixed the breaking changes in a sandbox, ran the tests, pushed to a{" "}
          <code className="font-mono">warden/</code> branch, waited for CI, and asked before opening
          the pull request. The repository owner approved it from this dashboard. Every tool call
          below went through the policy gate: <strong>allow</strong>, <strong>ask</strong> or{" "}
          <strong>deny</strong>.
        </p>
        <p className="mt-2 text-sm text-muted">
          This repository was held out: Warden was never tuned on it. Snapshot taken{" "}
          {whenFull(snapshot.exported_at)}.
        </p>
      </section>
      <JobLive initial={job} staticDiff={diff} />
    </main>
  );
}
