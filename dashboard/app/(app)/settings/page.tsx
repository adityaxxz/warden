import { Suspense } from "react";

import { Card, PageTitle } from "@/components/ui";
import { requireAccount } from "@/lib/api";

import { AccountActions } from "./AccountActions";
import { ApiTokens } from "./ApiTokens";

export const metadata = { title: "Settings · Warden" };

export default function SettingsPage() {
  return (
    <>
      <PageTitle title="Settings" />
      <Suspense fallback={<p className="text-muted">Loading…</p>}>
        <SettingsBody />
      </Suspense>
    </>
  );
}

async function SettingsBody() {
  const me = await requireAccount({ allowNoInstall: true });
  return (
    <div className="space-y-5">
      <Card>
        <h2 className="text-lg font-semibold">Account</h2>
        <dl className="mt-3 grid gap-3 text-sm sm:grid-cols-3">
          <div><dt className="text-muted">GitHub login</dt><dd className="font-mono">{me.login}</dd></div>
          <div><dt className="text-muted">Role</dt><dd>{me.is_admin ? "Admin" : "User"}</dd></div>
          <div><dt className="text-muted">Beta access</dt><dd>{me.beta_status === "allowed" ? "Allowed" : me.beta_status === "blocked" ? "Blocked" : "On the waitlist"}</dd></div>
        </dl>
      </Card>
      <AccountActions login={me.login} />
      <ApiTokens />
    </div>
  );
}
