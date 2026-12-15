import { Suspense } from "react";

import { Card, Notice, PageTitle, buttonPrimary } from "@/components/ui";
import { requireAccount } from "@/lib/api";
import { INSTALL_URL } from "@/lib/config";

export const metadata = { title: "Connect · Warden" };

const CAN = [
  "Contents: read and write, used only to push warden/* branches",
  "Pull requests: read and write, to open the fix PR and comment",
  "Checks: read, to wait for your CI on its own push",
  "Metadata: read",
];
const CANNOT = [
  "Change GitHub Actions workflows",
  "Push to your default branch (the policy gate denies it)",
  "Read Actions logs or secrets",
];

export default function Connect() {
  return (
    <>
      <PageTitle title="Connect your repositories">
        Install the Warden app on the public repositories you want it to watch.
      </PageTitle>
      <Suspense fallback={<p className="text-muted">Loading…</p>}>
        <ConnectBody />
      </Suspense>
    </>
  );
}

async function ConnectBody() {
  const me = await requireAccount({ allowNoInstall: true });
  return (
    <div className="space-y-5">
      <ol aria-label="Progress" className="flex flex-wrap gap-2 text-sm">
        <li className="rounded-full bg-green-ground px-3 py-1 font-semibold text-green-ink">1. Signed in as {me.login}</li>
        <li className={`rounded-full px-3 py-1 font-semibold ${me.installations ? "bg-green-ground text-green-ink" : "bg-amber-ground text-amber-ink"}`}>
          2. Install the app{me.installations ? " (done)" : ""}
        </li>
        <li className="rounded-full bg-grey-ground px-3 py-1 font-semibold text-grey-ink">3. Enable repositories</li>
      </ol>
      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <h2 className="font-semibold">What the app can do</h2>
          <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-muted">
            {CAN.map((x) => <li key={x}>{x}</li>)}
          </ul>
        </Card>
        <Card>
          <h2 className="font-semibold">What it cannot do</h2>
          <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-muted">
            {CANNOT.map((x) => <li key={x}>{x}</li>)}
          </ul>
        </Card>
      </div>
      <Notice tone="amber">
        Public repositories only during the beta: the model provider&apos;s terms may allow prompts to
        be used for training, so private code is never sent to it.
      </Notice>
      <div>
        <a href={INSTALL_URL} className={buttonPrimary}>Install on GitHub</a>
        <p className="mt-3 text-sm text-muted">
          After you install, GitHub sends you back here. Warden checks the installation against your
          own GitHub account before it shows any repository.
        </p>
      </div>
    </div>
  );
}
