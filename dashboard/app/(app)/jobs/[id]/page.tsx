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
      <nav aria-label="Breadcrumb" className="mb-4 text-sm text-muted">
        <Link href="/jobs" className="underline-offset-2 hover:underline">Jobs</Link> <span aria-hidden="true">/</span>{" "}
        <span>Job</span>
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
