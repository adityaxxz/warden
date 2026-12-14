import Link from "next/link";
import { notFound } from "next/navigation";
import { Suspense } from "react";

import { Notice } from "@/components/ui";
import { apiGet, requireAccount } from "@/lib/api";
import type { JobDetail } from "@/lib/types";

import { JobLive } from "./JobLive";

export const metadata = { title: "Job · Warden" };

export default function JobPage({ params }: PageProps<"/jobs/[id]">) {
  return (
    <>
      <nav aria-label="Breadcrumb" className="mb-5 flex flex-wrap items-center gap-x-4 gap-y-2">
        <Link
          href="/jobs"
          aria-label="Back to all jobs"
          className="group inline-flex items-center gap-1.5 rounded-md border border-line bg-card px-3 py-1.5 text-sm font-semibold text-ink shadow-sm transition-colors hover:border-accent/50 hover:bg-cyan-50 hover:text-accent"
        >
          <svg aria-hidden="true" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className="h-4 w-4 transition-transform group-hover:-translate-x-0.5">
            <path d="M12.5 4.5 7 10l5.5 5.5" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          All jobs
        </Link>
        <span className="text-sm text-muted">
          <Link href="/jobs" className="underline-offset-2 hover:text-accent hover:underline">Jobs</Link>
          <span aria-hidden="true" className="mx-1.5">/</span>
          <span aria-current="page" className="text-ink">This job</span>
        </span>
      </nav>
      <Suspense fallback={<p className="text-muted">Loading the job…</p>}>
        <JobBody params={params} />
      </Suspense>
    </>
  );
}

async function JobBody({ params }: { params: Promise<{ id: string }> }) {
  await requireAccount();
  const { id } = await params;
  const res = await apiGet<JobDetail>(`/jobs/${encodeURIComponent(id)}`);
  if (res.status === 404) notFound();
  if (!res.data) return <Notice tone="red">Could not load this job: {res.detail}</Notice>;
  return <JobLive initial={res.data} />;
}
