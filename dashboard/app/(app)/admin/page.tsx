import { notFound } from "next/navigation";
import { Suspense } from "react";

import { Notice, PageTitle } from "@/components/ui";
import { apiGet, requireAccount } from "@/lib/api";
import type { AdminAccounts, AdminOverview } from "@/lib/types";

import { Overview } from "./Overview";
import { UsersAdmin } from "./UsersAdmin";

export const metadata = { title: "Admin · Warden" };

// Admins only (Checkpoint 3.9): everyone else gets the same 404 as a page that does not exist,
// and the API refuses them anyway.
export default function AdminPage() {
  return (
    <>
      <PageTitle title="Admin">Only admins (ADMIN_GITHUB_IDS) can see this page.</PageTitle>
      <Suspense fallback={<p className="text-muted">Loading…</p>}>
        <AdminBody />
      </Suspense>
    </>
  );
}

async function AdminBody() {
  const me = await requireAccount({ allowNoInstall: true });
  if (!me.is_admin) notFound();
  const [res, overview] = await Promise.all([
    apiGet<AdminAccounts>("/admin/accounts"),
    apiGet<AdminOverview>("/admin/overview"),
  ]);
  if (res.status === 404) notFound();
  return (
    <div className="space-y-5">
      {overview.data ? (
        <Overview data={overview.data} />
      ) : (
        <Notice tone="red">Could not load the overview: {overview.detail}</Notice>
      )}
      {res.data ? <UsersAdmin initial={res.data} /> : <Notice tone="red">Could not load accounts: {res.detail}</Notice>}
    </div>
  );
}
