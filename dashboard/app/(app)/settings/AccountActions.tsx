"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { Card, buttonDanger, buttonSecondary } from "@/components/ui";
import { apiFetch } from "@/lib/client";
import { APP_SLUG } from "@/lib/config";

export function AccountActions() {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);

  async function run(path: string, method: "POST" | "DELETE") {
    setBusy(true);
    setError(null);
    const res = await apiFetch<null>(path, { method });
    setBusy(false);
    if (!res.ok) {
      setError(res.detail);
      return;
    }
    router.push("/");
    router.refresh();
  }

  return (
    <>
      <Card>
        <h2 className="text-lg font-semibold">Sessions</h2>
        <p className="mt-2 text-sm text-muted">Sign out here, or end every session of your account on every device.</p>
        <div className="mt-4 flex flex-wrap gap-3">
          <button type="button" className={buttonSecondary} disabled={busy} onClick={() => void run("/auth/logout", "POST")}>Sign out</button>
          <button type="button" className={buttonSecondary} disabled={busy} onClick={() => void run("/auth/logout-everywhere", "POST")}>Sign out everywhere</button>
        </div>
      </Card>
      <Card>
        <h2 className="text-lg font-semibold">Delete account</h2>
        <div className="mt-2 space-y-2 text-sm text-muted">
          <p>Deleting your account removes your Warden sign-in, every session, and your link to the app&apos;s installations.</p>
          <p>
            Job history, approvals and repository settings belong to the installation, which teammates may share, so
            they stay until the Warden app is uninstalled on GitHub. To remove them and stop Warden receiving events,
            uninstall the app:{" "}
            <a className="text-accent underline" href={`https://github.com/settings/installations`}>GitHub installations</a>{" "}
            (the app is <span className="font-mono">{APP_SLUG}</span>).
          </p>
        </div>
        {error ? <p role="alert" className="mt-3 text-sm font-semibold text-red-ink">{error}</p> : null}
        <div className="mt-4 flex flex-wrap gap-3">
          {confirming ? (
            <>
              <button type="button" className={buttonDanger} disabled={busy} onClick={() => void run("/me", "DELETE")}>Yes, delete my account</button>
              <button type="button" className={buttonSecondary} disabled={busy} onClick={() => setConfirming(false)}>Cancel</button>
            </>
          ) : (
            <button type="button" className={buttonDanger} onClick={() => setConfirming(true)}>Delete account</button>
          )}
        </div>
      </Card>
    </>
  );
}
