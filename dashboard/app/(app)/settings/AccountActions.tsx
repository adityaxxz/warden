"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { Card, buttonDanger, buttonSecondary } from "@/components/ui";
import { apiFetch } from "@/lib/client";
import { APP_SLUG } from "@/lib/config";

export function AccountActions({ login }: { login: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [typed, setTyped] = useState("");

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
          <p>Deleting your account removes your Warden sign-in, every session, and your links to the app&apos;s installations.</p>
          <p>
            <strong className="text-ink">On your personal GitHub account</strong> (repositories under{" "}
            <span className="font-mono">{login}/</span>), Warden also erases everything it holds: the repositories&apos;
            settings and every job, approval, audit record and changed file. This cannot be undone; the repositories
            come back switched off if you sign in again.
          </p>
          <p>
            Installations on an <strong className="text-ink">organization</strong> belong to everyone in it, so their
            history stays. To stop Warden receiving events at all, uninstall the app (
            <span className="font-mono">{APP_SLUG}</span>) on{" "}
            <a className="text-accent underline" href="https://github.com/settings/installations">GitHub</a>.
          </p>
        </div>
        {error ? <p role="alert" className="mt-3 text-sm font-semibold text-red-ink">{error}</p> : null}
        <div className="mt-4 flex flex-wrap gap-3">
          {confirming ? (
            <div className="w-full space-y-3">
              <label htmlFor="confirm-login" className="block text-sm font-semibold text-ink">
                Type your GitHub login, <span className="font-mono">{login}</span>, to confirm
              </label>
              <input id="confirm-login" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off"
                className="w-full max-w-xs rounded-md border border-line bg-card px-2 py-1 font-mono text-sm" />
              <div className="flex flex-wrap gap-3">
                <button type="button" className={buttonDanger} disabled={busy || typed.trim().toLowerCase() !== login.toLowerCase()}
                  onClick={() => void run("/me", "DELETE")}>Delete my account and its data</button>
                <button type="button" className={buttonSecondary} disabled={busy} onClick={() => { setConfirming(false); setTyped(""); }}>Cancel</button>
              </div>
            </div>
          ) : (
            <button type="button" className={buttonDanger} onClick={() => setConfirming(true)}>Delete account</button>
          )}
        </div>
      </Card>
    </>
  );
}
